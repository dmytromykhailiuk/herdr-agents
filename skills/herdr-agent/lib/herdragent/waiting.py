import datetime as dt
import json
import os
import shutil
import time

from .core import EXIT_ERR, env_float, log
from .herdr import (HerdrError, agent_info, focus_tab, herdr, notify, pane_exists, pane_tab, screen, tab_focused,
                    tab_info)
from .results import (API_ERROR_PREFIX, CONTINUE_PROMPT, STATUS_EXIT, agent_dir, api_error_check,
                      api_error_hint, cli_ref, emit, fresh_done, iter_metas, read_result, switching,
                      take_meta_field, transcript_fallback, transcript_last, update_meta)
from .spawn import (ensure_submitted, input_empty, last_prompt, launches_call, ready_for_input, send_prompt,
                    turn_started)


RESULT_SETTLE_S = 5.0
SETTLE_POLL_S = 0.25
PENDING_GRACE_S = 30.0
TRANSCRIPT_TAIL_LINES = 400
TRANSCRIPT_TAIL_BYTES = 1 << 20
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
FRESH_KEYS = ("pane_id", "tab_id", "claude_config_dir", "last_prompt_at_ns", "relaunched_at_ns",
              "relaunch_kept_result_ns")


def set_meta(meta, **fields):
    """Record fields in memory and on disk without writing back the rest of the in-memory copy;
    FRESH_KEYS are taken from disk, where a relaunch may have moved them."""
    meta.update(fields)
    fresh = update_meta(meta["id"], base=meta, **fields)
    for key in FRESH_KEYS:
        if fresh and key in fresh:
            meta[key] = fresh[key]
    return meta


def disk_meta(meta):
    """meta.json as it is on disk now, or the in-memory copy when it cannot be read."""
    try:
        with open(os.path.join(agent_dir(meta["id"]), "meta.json"), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return meta
    return doc if isinstance(doc, dict) else meta


def take_fresh(meta, fresh):
    for key in FRESH_KEYS:
        if key in fresh:
            meta[key] = fresh[key]
    return meta


def turn_since(meta, since=0):
    """Start of the turn being waited for: the last prompt, or the last relaunch by
    `switch-profile`, whichever is later; nothing written before it belongs to the turn."""
    return max(since or 0, meta.get("last_prompt_at_ns") or 0, meta.get("relaunched_at_ns") or 0)


def result_since(meta, r, since):
    """Turn start for result r: since, except for the result `switch-profile` found already answering
    the current prompt and kept (relaunched with no new prompt), whose turn began at that prompt."""
    written = (r or {}).get("written_at_ns", 0)
    prompt_ns = meta.get("last_prompt_at_ns") or 0
    if written and written == meta.get("relaunch_kept_result_ns") and written > prompt_ns:
        return min(since, prompt_ns)
    return since


def relaunched(meta, fresh):
    return (fresh.get("relaunched_at_ns") or 0) > (meta.get("relaunched_at_ns") or 0)


def switch_failure(fresh, since):
    """The `switch_failed` record of an agent whose relaunch failed after since, or None."""
    failed = fresh.get("switch_failed")
    if not isinstance(failed, dict):
        return None
    at = failed.get("at_ns")
    return failed if not isinstance(at, int) or at > since else None


def switch_failed_result(meta, failed):
    set_meta(meta, status="dead")
    return "dead", None, {"screen": "", "hint":
            f"relaunch on the target profile failed: {failed.get('error') or 'unknown error'}; its sub-agents were "
            f"left running; resume it by hand with claude --resume {meta.get('session_id') or '<session_id>'}"}


def deliver_switch_prompt(meta, fresh):
    """Send the relaunch prompt `switch-profile` could not deliver. Several waiters may watch one
    agent, so the prompt is taken from meta.json under its lock and only the taker sends it.
    Returns (status, extra) of the send, or None when there was nothing to send."""
    if not fresh.get("pending_switch_prompt"):
        return None
    pending = take_meta_field(meta["id"], "pending_switch_prompt")
    text = pending.get("text") if isinstance(pending, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    log(f"{meta['id']}: sending the relaunch prompt switch-profile could not deliver")
    _meta, sent, extra = send_prompt(meta, text)
    if sent in ("busy", "blocked"):
        update_meta(meta["id"], pending_switch_prompt=pending)
    elif sent != "working":
        log(f"{meta['id']}: relaunch prompt not delivered ({sent}: {extra.get('error') or extra.get('hint') or ''})")
    return sent, extra


def iso_ns(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        d = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return (d - EPOCH) // dt.timedelta(microseconds=1) * 1000


def transcript_tail(path):
    """Parsed entries of the last lines of a session transcript; [] when it cannot be read."""
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - TRANSCRIPT_TAIL_BYTES))
            data = f.read()
    except OSError:
        return []
    lines = data.split(b"\n")
    if size > TRANSCRIPT_TAIL_BYTES:
        lines = lines[1:]
    entries = []
    for line in lines[-TRANSCRIPT_TAIL_LINES:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            entries.append(e)
    return entries


def turn_activity_after(path, after_ns):
    """True when the transcript shows a turn going on after after_ns: a user or assistant
    entry, or a dequeued message, with a later timestamp."""
    for e in transcript_tail(path):
        kind = e.get("type")
        if kind in ("user", "assistant") or (kind == "queue-operation" and e.get("operation") == "dequeue"):
            ts = iso_ns(e.get("timestamp"))
            if ts is not None and ts > after_ns:
                return True
    return False


def queue_activity_since(path, since_ns):
    for e in transcript_tail(path):
        if e.get("type") == "queue-operation":
            ts = iso_ns(e.get("timestamp"))
            if ts is not None and ts > since_ns:
                return True
    return False


def result_settle_s():
    return max(0.0, env_float("HERDR_AGENT_RESULT_SETTLE_S", RESULT_SETTLE_S))


def settled(meta, r, window, poll=SETTLE_POLL_S):
    """True when no newer result.json and no new turn in the transcript appear within
    `window` seconds; False as soon as either does."""
    written = r.get("written_at_ns", 0)
    path = r.get("transcript_path")
    end = time.monotonic() + window
    while True:
        newer = read_result(meta)
        if newer and newer.get("written_at_ns", 0) > written:
            return False
        if turn_activity_after(path, written):
            return False
        if time.monotonic() >= end:
            return True
        time.sleep(poll)


def do_wait(meta, timeout, poll=1.0):
    """Block until the current turn finishes. Returns (status, result_text, extra)."""
    deadline = time.monotonic() + timeout if timeout else None
    since = turn_since(meta)
    seen_working = False
    idle_since = None
    bg_noted = False
    blocked_since = None
    rejected_ns = 0
    risky = False
    pending_ns, pending_at = None, None
    agent_gone = False
    switch_seen = False
    undelivered = None
    while True:
        moving = switching(meta["id"])
        fresh = meta if moving else disk_meta(meta)
        if moving:
            switch_seen = True
        elif switch_seen or relaunched(meta, fresh):
            switch_seen = False
            seen_working, idle_since, blocked_since = False, None, None
            bg_noted = False
            since = turn_since(take_fresh(meta, fresh), since)
        r = read_result(meta)
        turn = result_since(meta, r, since)
        if r and r.get("written_at_ns", 0) > max(turn, rejected_ns):
            written = r.get("written_at_ns", 0)
            path = r.get("transcript_path")
            final, quiet = True, False
            if r.get("background_tasks"):
                final = False
                if not bg_noted:
                    log(f"{meta['id']}: turn ended with background tasks still running; waiting for them")
                    bg_noted = True
            elif r.get("pending_messages") and not agent_gone:
                if pending_ns != written:
                    log(f"{meta['id']}: turn ended with queued task notifications; waiting for the next turn")
                    pending_ns, pending_at, risky = written, time.monotonic(), True
                if time.monotonic() - pending_at < PENDING_GRACE_S or turn_activity_after(path, written):
                    final = False
                else:
                    log(f"{meta['id']}: no new turn {PENDING_GRACE_S:g}s after the queued task notifications; "
                        f"taking the last result")
                    quiet = True
            if final:
                if (not agent_gone and not quiet and (bg_noted or risky or queue_activity_since(path, turn))
                        and not settled(meta, r, result_settle_s())):
                    log(f"{meta['id']}: a new turn started after the result; waiting for it")
                    rejected_ns, seen_working, idle_since = written, True, None
                    bg_noted, risky = False, True
                    continue
                text = r.get("message") or ""
                if not text.strip():
                    text = transcript_fallback(meta, turn)
                if api_error_check(meta, turn, text):
                    return api_error_result(meta, text, r.get("source"))
                set_meta(meta, status="done")
                return "done", text, {"source": r.get("source")}

        info = agent_info(meta["id"])
        if info is None and moving:
            if deadline and time.monotonic() > deadline:
                set_meta(meta, status="timeout")
                return "timeout", None, {"hint": f"still running; resume with `{cli_ref()} wait {meta['id']}`"}
            time.sleep(poll)
            continue
        if info is None:
            failed = switch_failure(disk_meta(meta), since)
            if failed:
                return switch_failed_result(meta, failed)
            r = read_result(meta)
            if r and r.get("written_at_ns", 0) > max(result_since(meta, r, since), rejected_ns) and not agent_gone:
                agent_gone = True
                continue
            set_meta(meta, status="dead")
            alive = pane_exists(meta.get("pane_id"))
            return "dead", None, {"screen": screen(meta) if alive else "",
                                  "hint": "agent exited" if alive else "tab/pane was closed"}
        if info.get("pane_id") and info["pane_id"] != meta.get("pane_id"):
            set_meta(meta, pane_id=info["pane_id"], tab_id=info.get("tab_id"))

        state = "switching" if moving else info.get("agent_status")
        now = time.monotonic()
        if state != "blocked":
            blocked_since = None
        if state == "working":
            seen_working, idle_since = True, None
        elif state == "blocked" and now - (blocked_since := blocked_since or now) < 2:
            pass
        elif state == "blocked":
            set_meta(meta, status="blocked")
            return "blocked", None, {"screen": screen(meta), "hint":
                    f"answer with `{cli_ref()} keys {meta['id']} <keys>` then `{cli_ref()} wait {meta['id']} --close`"}
        elif state in ("idle", "done") and not bg_noted and (delivery := deliver_switch_prompt(meta, fresh)):
            idle_since = None
            if delivery[0] == "working":
                since = turn_since(meta, since)
            elif delivery[0] not in ("busy", "blocked"):
                undelivered = delivery
        elif state in ("idle", "done") and not bg_noted:
            idle_since = idle_since or now
            grace = 8 if seen_working else 45
            if now - idle_since > grace:
                text, marked = transcript_last(meta, since)
                if text and (marked or text.lstrip().startswith(API_ERROR_PREFIX)):
                    return api_error_result(meta, text, "transcript-fallback")
                if text:
                    set_meta(meta, status="done")
                    return "done", text, {"source": "transcript-fallback"}
                set_meta(meta, status="no_result")
                hint = "agent is idle but produced no final message (interrupted, API error, or prompt never started)"
                if undelivered:
                    sent, sent_extra = undelivered
                    hint = (f"the relaunch prompt after the profile switch was not delivered ({sent}: "
                            f"{sent_extra.get('error') or sent_extra.get('hint') or ''})")
                return "no_result", None, {"screen": screen(meta), "hint": hint}
        else:
            idle_since = None

        if deadline and now > deadline:
            set_meta(meta, status="timeout")
            return "timeout", None, {"hint": f"still running; resume with `{cli_ref()} wait {meta['id']}`"}
        time.sleep(poll)


def api_error_result(meta, text, source):
    set_meta(meta, status="api_error", api_error=(text or "").strip()[:500])
    return "api_error", None, {"source": source, "api_error": meta["api_error"]}


def wait_turn(meta, timeout):
    """do_wait, plus one automatic `continue` when the turn ended on an API error
    (sleep, lost connection) and the session is still alive."""
    started = time.monotonic()
    status, text, extra = do_wait(meta, timeout)
    if status == "api_error" and switching(meta["id"]):
        status, text, extra = wait_after_switch(meta, timeout, started, (status, text, extra))
    if status != "api_error":
        return status, text, extra
    first = extra.get("api_error")
    info = agent_info(meta["id"])
    if info is not None and pane_exists(info.get("pane_id") or meta.get("pane_id")):
        log(f"{meta['id']}: turn ended on an API error ({first[:120]!r}); sending one automatic continue")
        set_meta(meta, auto_continues=meta.get("auto_continues", 0) + 1)
        settle = time.monotonic() + 15
        while time.monotonic() < settle and (info or {}).get("agent_status") == "working":
            time.sleep(0.5)
            info = agent_info(meta["id"])
        meta, sent, sent_extra = send_prompt(meta, CONTINUE_PROMPT)
        note = "sent after API error: " + first[:200]
        if sent == "working":
            left = max(60, timeout - (time.monotonic() - started)) if timeout else timeout
            status, text, extra = do_wait(meta, left)
            if status != "api_error":
                return status, text, dict(extra, auto_continue=note)
            why = extra.get("api_error") or status
        elif sent in ("blocked", "dead"):
            return sent, None, dict(sent_extra, auto_continue="continue not delivered: " + sent)
        else:
            why = f"continue not delivered ({sent}: {sent_extra.get('hint') or sent_extra.get('error') or ''})"
    else:
        why = "session is gone (tab/pane closed), no automatic continue"
    set_meta(meta, status="api_error")
    return "api_error", None, {"api_error": first, "auto_continue": why, "hint": api_error_hint(meta)}


def wait_after_switch(meta, timeout, started, outcome, poll=1.0):
    """A turn that ended on an API error while `switch-profile` relaunches the agent: the switch
    sends its own prompt, so wait for the relaunch and then for that prompt's turn instead of
    sending a continue."""
    log(f"{meta['id']}: turn ended on an API error while the agent is relaunched on another profile; "
        f"waiting for the relaunch")
    before = turn_since(meta)
    while switching(meta["id"]):
        if timeout and time.monotonic() - started > timeout:
            set_meta(meta, status="timeout")
            return "timeout", None, {"hint": f"still running; resume with `{cli_ref()} wait {meta['id']}`"}
        time.sleep(poll)
    fresh = disk_meta(meta)
    if (turn_since(fresh) <= before and not fresh.get("pending_switch_prompt")
            and not switch_failure(fresh, before)):
        return outcome
    take_fresh(meta, fresh)
    left = max(60, timeout - (time.monotonic() - started)) if timeout else timeout
    return do_wait(meta, left)


WAIT_SETTLE_S = 2.0
PROMPT_WATCHDOG_S = 60.0


def is_interactive(meta):
    return bool(meta.get("interactive"))


def waiting_key(state):
    if state == "blocked":
        return "blocked"
    if state in ("idle", "done"):
        return "idle"
    return None


def notify_waiting(meta, key):
    if tab_focused(meta.get("tab_id")):
        return False
    what = "a dialog needs an answer" if key == "blocked" else "an answer is needed"
    return notify(f"{meta['id']} is waiting for you", f"{meta.get('kind') or 'agent'}: {what}")


def prompt_watchdog_s():
    return max(0.0, env_float("HERDR_AGENT_PROMPT_WATCHDOG_S", PROMPT_WATCHDOG_S))


def prompt_watchdog(meta, state):
    """Re-send the last prompt once when, PROMPT_WATCHDOG_S after it, the agent is ready for input
    with an empty input box and no sign of a turn; notify the user when the re-send does not start
    one either. True once the current prompt needs no more watching."""
    sent_ns = meta.get("last_prompt_at_ns") or 0
    if not sent_ns or meta.get("watchdog_resent_at_ns", 0) >= sent_ns:
        return True
    if time.time_ns() - sent_ns < prompt_watchdog_s() * 1e9:
        return False
    if not ready_for_input(state, exhausted=True):
        return False
    if turn_started(meta, sent_ns):
        return True
    if not input_empty(meta):
        return False
    text = last_prompt(meta)
    if not text:
        return True
    log(f"{meta['id']}: prompt was lost after start, re-sending")
    now = time.time_ns()
    set_meta(meta, last_prompt_at_ns=now, watchdog_resent_at_ns=now)
    try:
        herdr("agent", "prompt", meta["id"], text, timeout=60)
        ensure_submitted(meta, text, attempts=0)
    except HerdrError as e:
        log(f"{meta['id']}: re-send failed: {e}")
    if not turn_started(meta, now):
        log(f"{meta['id']}: the re-sent prompt did not start a turn either; notifying the user")
        notify_waiting(meta, "idle")
    return True


def record_plan_approval(meta, doc):
    if meta.get("kind") != "planner" or doc.get("status") != "approved":
        return None
    plan_path = (doc.get("paths") or {}).get("plan") or doc.get("result_file")
    sid = meta.get("parent_session_id")
    if not plan_path or not sid:
        return None
    try:
        from .hooks.plan_exit import write_marker
        return str(write_marker(sid, plan_path))
    except Exception as e:
        log(f"{meta['id']}: plan-approval marker not written: {e!r}")
        return None


def interactive_done(meta, doc):
    set_meta(meta, status="done", done_status=doc.get("status"))
    extra = {"done": doc}
    marker = record_plan_approval(meta, doc)
    if marker:
        extra["plan_approval"] = marker
        extra["hint"] = plan_approved_hint(doc)
    return "done", None, extra


def plan_approved_hint(doc):
    from .context import MODE_HINT, PLAN_APPROVED_LINE
    plan = (doc.get("paths") or {}).get("plan") or doc.get("result_file") or "<plan path>"
    line = PLAN_APPROVED_LINE.replace("<plan path>", plan)
    return f"if plan mode is on, call ExitPlanMode with the one line \"{line}\". {MODE_HINT}"


def turn_api_error(meta):
    """Text of the API error the last turn ended on, or None."""
    since = turn_since(meta)
    r = read_result(meta)
    if r and r.get("written_at_ns", 0) > since:
        text = r.get("message") or ""
    else:
        text, marked = transcript_last(meta, since)
        return text if text and marked else None
    return text if text and api_error_check(meta, since, text) else None


def wait_interactive(meta, timeout, poll=1.0):
    """Wait for `herdr-agent done` (done.json). A turn ending, a dialog or an idle agent is not
    an outcome: it only notifies the user once per episode. Returns (status, None, extra)."""
    deadline = time.monotonic() + timeout if timeout else None
    since = turn_since(meta)
    key, key_since, handled = None, None, False
    continued = False
    watched_ns = None
    switch_seen = False
    while True:
        moving = switching(meta["id"])
        fresh = meta if moving else disk_meta(meta)
        if moving:
            switch_seen = True
        elif switch_seen or relaunched(meta, fresh):
            switch_seen = False
            key, key_since, handled = None, None, False
            since = turn_since(take_fresh(meta, fresh), since)
        doc = fresh_done(meta, since)
        if doc:
            return interactive_done(meta, doc)
        info = agent_info(meta["id"])
        if moving:
            if info and info.get("pane_id") and info["pane_id"] != meta.get("pane_id"):
                set_meta(meta, pane_id=info["pane_id"], tab_id=info.get("tab_id"))
            if deadline and time.monotonic() > deadline:
                set_meta(meta, status="timeout")
                return "timeout", None, {"hint": f"still running; resume with `{cli_ref()} wait {meta['id']}`"}
            time.sleep(poll)
            continue
        if info is None:
            doc = fresh_done(meta, since)
            if doc:
                return interactive_done(meta, doc)
            failed = switch_failure(disk_meta(meta), since)
            if failed:
                return switch_failed_result(meta, failed)
            set_meta(meta, status="dead")
            alive = pane_exists(meta.get("pane_id"))
            closed = close_tree(meta["id"], force=True)
            return "dead", None, {"screen": screen(meta) if alive else "",
                                  "hint": "agent exited" if alive else "tab/pane was closed",
                                  "closed_children": ", ".join(closed) or None}
        if info.get("pane_id") and info["pane_id"] != meta.get("pane_id"):
            set_meta(meta, pane_id=info["pane_id"], tab_id=info.get("tab_id"))

        if waiting_key(info.get("agent_status")) == "idle":
            delivery = deliver_switch_prompt(meta, fresh)
            if delivery and delivery[0] == "working":
                since = turn_since(meta, since)
                key, key_since, handled = None, None, False
                time.sleep(poll)
                continue

        if meta.get("last_prompt_at_ns") != watched_ns and prompt_watchdog(meta, info.get("agent_status")):
            watched_ns = meta.get("last_prompt_at_ns")

        now = time.monotonic()
        new_key = waiting_key(info.get("agent_status"))
        if new_key != key:
            key, key_since, handled = new_key, now, False
        if key and not handled and now - key_since >= WAIT_SETTLE_S:
            handled = True
            notify_waiting(meta, key)
            if key == "idle":
                text = turn_api_error(meta)
                if text:
                    if continued:
                        set_meta(meta, status="api_error", api_error=text.strip()[:500])
                        return "api_error", None, {"api_error": meta["api_error"],
                                                   "auto_continue": "already sent once in this wait",
                                                   "hint": api_error_hint(meta)}
                    continued = True
                    log(f"{meta['id']}: turn ended on an API error ({text[:120]!r}); sending one automatic continue")
                    set_meta(meta, auto_continues=meta.get("auto_continues", 0) + 1)
                    meta, sent, sent_extra = send_prompt(meta, CONTINUE_PROMPT)
                    if sent not in ("working", "blocked"):
                        set_meta(meta, status="api_error")
                        return "api_error", None, {"api_error": text.strip()[:500],
                                                   "auto_continue": f"continue not delivered ({sent})",
                                                   "hint": api_error_hint(meta)}
                    key, key_since, handled = None, None, False

        if deadline and now > deadline:
            set_meta(meta, status="timeout")
            return "timeout", None, {"hint": f"still running; resume with `{cli_ref()} wait {meta['id']}`"}
        time.sleep(poll)


def wait_any(meta, timeout):
    if is_interactive(meta):
        return wait_interactive(meta, timeout)
    return wait_turn(meta, timeout)


def descendants(agent_id, keep_failed=False):
    """Descendant metas of agent_id, deepest first. With keep_failed, an agent whose relaunch on
    another profile failed is left out with its whole subtree: its sub-agents were left running."""
    children = {}
    for _name, m in iter_metas():
        if m and m.get("parent_agent_id"):
            children.setdefault(m["parent_agent_id"], []).append(m)
    order, seen = [], {agent_id}

    def walk(aid):
        for child in children.get(aid, []):
            if child["id"] in seen or (keep_failed and child.get("switch_failed")):
                continue
            seen.add(child["id"])
            walk(child["id"])
            order.append(child)
    walk(agent_id)
    return order


def close_tree(agent_id, force=True, keep_failed=False):
    """Close the descendants of agent_id (not the agent itself). Bottom-up, so a closing
    orchestrator never sees its child die and starts a cascade of its own."""
    closed = []
    for m in descendants(agent_id, keep_failed):
        if m.get("closed"):
            continue
        try:
            if not force and (agent_info(m["id"]) or {}).get("agent_status") == "working":
                continue
            m["closed_by"] = f"cascade:{agent_id}"
            close_agent(m, keep_files=True)
            closed.append(m["id"])
        except HerdrError as e:
            log(f"{m['id']}: cascade close failed: {e}")
    return closed


def parent_gone(meta, metas):
    parent = metas.get(meta.get("parent_agent_id"))
    if parent is None:
        return True
    if parent.get("switch_failed"):
        return False
    if parent.get("closed"):
        return True
    if switching(parent["id"]):
        return False
    try:
        return agent_info(parent["id"]) is None and not pane_exists(parent.get("pane_id"))
    except HerdrError:
        return False


def find_orphans():
    from .sessions import current_socket, in_current
    metas = {name: m for name, m in iter_metas() if m}
    current = current_socket()
    orphans = []
    for m in metas.values():
        if not m.get("parent_agent_id") or m.get("closed") or not in_current(m, current) or switching(m["id"]):
            continue
        try:
            alive = agent_info(m["id"]) is not None or pane_exists(m.get("pane_id"))
        except HerdrError:
            continue
        if alive and parent_gone(m, metas):
            orphans.append(m)
    return orphans


def close_orphans(dry_run=False, out=None):
    closed = []
    for m in find_orphans():
        if out:
            out(f"close {m['id']} (orphan: parent {m['parent_agent_id']} is gone)")
        if dry_run:
            closed.append(m["id"])
            continue
        try:
            close_tree(m["id"], force=True, keep_failed=True)
            m["closed_by"] = "orphan"
            close_agent(m, keep_files=True)
            closed.append(m["id"])
        except HerdrError as e:
            log(f"{m['id']}: orphan close failed: {e}")
    return closed


def return_focus(meta):
    target = pane_tab(meta.get("parent_pane_id")) or meta.get("parent_tab_id")
    return focus_tab(target) if target else False


def close_agent(meta, keep_files=False):
    """Close only what we created. Idempotent."""
    closed = None
    info = agent_info(meta["id"])
    pane_id = (info or {}).get("pane_id") or meta.get("pane_id")
    tab_id = (info or {}).get("tab_id") or meta.get("tab_id")
    if meta.get("created_tab"):
        tab = tab_info(tab_id)
        if tab and tab.get("pane_count", 1) <= 1 and pane_exists(pane_id):
            herdr("tab", "close", tab_id, timeout=30)
            closed = f"tab {tab_id}"
            if is_interactive(meta) and tab.get("focused"):
                return_focus(meta)
        elif pane_exists(pane_id):
            herdr("pane", "close", pane_id, timeout=30)
            closed = f"pane {pane_id}"
    if meta.get("session_id"):
        launches_call("forget", meta["session_id"])
    if keep_files:
        fields = {"status": meta.get("status") if meta.get("status") in ("done", "error") else "closed",
                  "closed": True}
        if meta.get("closed_by"):
            fields["closed_by"] = meta["closed_by"]
        set_meta(meta, **fields)
    else:
        shutil.rmtree(agent_dir(meta["id"]), ignore_errors=True)
    return closed


def finish(meta, status, text, extra, args, close_on_done):
    if status == "done" and close_on_done:
        try:
            if is_interactive(meta):
                children = close_tree(meta["id"], force=True)
                if children:
                    extra = dict(extra, closed_children=", ".join(children))
            closed = close_agent(meta, keep_files=args.keep_files)
            extra = dict(extra, closed=closed)
        except HerdrError as e:
            extra = dict(extra, close_error=str(e))
        if not args.keep_files:
            extra = dict(extra, files="removed")
    emit(meta, status, text, args.json, extra)
    return STATUS_EXIT.get(status, EXIT_ERR)
