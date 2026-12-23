"""Daily bookkeeping schedule: parse all bills at 21:30, clear at 03:00.

Pure time logic lives here so it can be unit-tested without the desktop
service.  Jobs only fire inside their window on the same calendar day:
if Moect was not running at 21:30, the next morning does not catch up
yesterday's parse; it simply waits for tonight.  Each job records the
date it last ran in state["schedule"] so a restart never re-runs a job
that already ran today.
"""
from datetime import datetime, time, timedelta

PARSE_TIME = time(21, 30)
CLEAR_TIME = time(3, 0)
# The clear window ends before the working morning so opening Moect at
# 10:00 never wipes bills the user is about to look at.
CLEAR_WINDOW_END = time(6, 0)

SCHEDULE_FIELDS = ("last_auto_parse_date", "last_auto_clear_date",
                   "last_auto_parse_at", "last_auto_clear_at",
                   "last_auto_parse_result", "last_auto_clear_result")


def normalize_schedule(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key in SCHEDULE_FIELDS:
        value = raw.get(key)
        out[key] = value if isinstance(value, str) else ""
    return out


def due_jobs(now, schedule, parse_enabled=True, clear_enabled=True):
    """Jobs due at local datetime ``now``: subset of ["parse", "clear"]."""
    schedule = normalize_schedule(schedule)
    today = now.date().isoformat()
    jobs = []
    if (clear_enabled and CLEAR_TIME <= now.time() < CLEAR_WINDOW_END
            and schedule["last_auto_clear_date"] != today):
        jobs.append("clear")
    if (parse_enabled and now.time() >= PARSE_TIME
            and schedule["last_auto_parse_date"] != today):
        jobs.append("parse")
    return jobs


def next_run(now, at):
    """Next local datetime at wall-clock ``at`` strictly after ``now``."""
    candidate = datetime.combine(now.date(), at)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def schedule_status(now, schedule, parse_enabled=True, clear_enabled=True):
    schedule = normalize_schedule(schedule)
    return {
        "auto_parse_enabled": bool(parse_enabled),
        "auto_clear_enabled": bool(clear_enabled),
        "parse_time": "21:30",
        "clear_time": "03:00",
        "next_parse_at": (next_run(now, PARSE_TIME).strftime("%Y-%m-%d %H:%M")
                          if parse_enabled else ""),
        "next_clear_at": (next_run(now, CLEAR_TIME).strftime("%Y-%m-%d %H:%M")
                          if clear_enabled else ""),
        **schedule,
    }


def claim_job(state, job, now):
    """Record that ``job`` is running today (parse: before it starts)."""
    schedule = state.setdefault("schedule", normalize_schedule(None))
    schedule[f"last_auto_{job}_date"] = now.date().isoformat()
    schedule[f"last_auto_{job}_at"] = now.strftime("%Y-%m-%d %H:%M")


def finish_job(state, job, now, result=None, error=None):
    schedule = state.setdefault("schedule", normalize_schedule(None))
    schedule[f"last_auto_{job}_at"] = now.strftime("%Y-%m-%d %H:%M")
    if error is not None:
        schedule[f"last_auto_{job}_result"] = f"失败：{error}"[:500]
    else:
        schedule[f"last_auto_{job}_date"] = now.date().isoformat()
        schedule[f"last_auto_{job}_result"] = str(result or "完成")[:500]


def run_due_jobs(state, now, parse_fn, clear_fn):
    """Run whichever jobs are due, recording date/result in the state.

    The parse date is claimed before it starts so a crash or restart
    mid-parse never triggers a second (paid) parse the same day.  The
    clear is idempotent, so its date is claimed only on success and a
    failure (e.g. a task still running) retries on the next tick inside
    the window.  Failures are recorded, never raised.
    """
    settings = state.get("settings") or {}
    schedule = state.setdefault("schedule", normalize_schedule(None))
    jobs = due_jobs(now, schedule,
                    parse_enabled=settings.get("auto_parse_enabled", True),
                    clear_enabled=settings.get("auto_clear_enabled", True))
    for job in jobs:
        if job == "parse":
            claim_job(state, job, now)
        try:
            result = parse_fn() if job == "parse" else clear_fn()
            finish_job(state, job, now, result=result)
        except Exception as error:  # keep the scheduler alive
            finish_job(state, job, now, error=error)
    return jobs


def summarize_parse_results(results):
    """Roll per-contact analyze results into one parse summary."""
    results = list(results or [])
    failures = [r.get("display") or r.get("contact_id") or "未知会话"
                for r in results if r.get("error")]
    failed_batches = [
        f"{r.get('display') or r.get('contact_id')}第{b.get('batch')}批"
        for r in results for b in (r.get("failed_batches") or [])]
    return {
        "sessions": len(results),
        "succeeded": len(results) - len(failures),
        "failed": len(failures),
        "failures": failures,
        "found": sum(r.get("found") or 0 for r in results),
        "bills_recorded": sum(r.get("bills_recorded") or 0 for r in results),
        "problems": sum(r.get("problems") or 0 for r in results),
        "failed_batches": failed_batches,
    }


def run_parse_all(service, manual=True, full=False, pre_cleared=False,
                  day=None, contact_ids=None):
    """Sync WeChat messages, then parse every customer+supplier session.

    Duck-typed on the desktop service so tests can pass a fake.  A sync
    failure is reported but parsing still runs on the last snapshot.
    ``day``/``contact_ids`` pin the recognition to exactly the day and
    sessions whose old bills were cleared before syncing started.
    """
    sync_error = ""
    try:
        service.sync_sessions(manual=manual)
    except Exception as error:
        sync_error = str(error)
    analyze_all = getattr(service, "_bookkeeping_analyze_all_sync", None) \
        or service.bookkeeping_analyze_all
    payload = {"full": full}
    if day:
        payload["day"] = day
    if contact_ids is not None:
        payload["contact_ids"] = list(contact_ids)
    # Inspect instead of try/except TypeError: a TypeError raised
    # *inside* recognition must not re-run the whole batch (which
    # would clear the just-produced bills and pay for it twice).
    import inspect
    params = inspect.signature(analyze_all).parameters
    if "pre_cleared" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD
            for p in params.values()):
        result = analyze_all(payload, pre_cleared=pre_cleared)
    else:
        result = analyze_all(payload)
    summary = summarize_parse_results(result.get("results"))
    summary["sync_error"] = sync_error
    return {**result, **summary}
