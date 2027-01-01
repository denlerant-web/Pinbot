"""Read-only diagnosis for a failed YouTube channel check.

Only fixed classifications and server times are exposed. Never persist provider
bodies, headers, log identifiers, account identifiers or authorization data.
"""

import json
import re
import time

from . import youtube_api as yt

TOOL = "YOUTUBE_LIST_CHANNELS"
SCHEMA = """CREATE TABLE IF NOT EXISTS yt_diagnosis(
    owner TEXT PRIMARY KEY, job TEXT NOT NULL, checked INTEGER NOT NULL, summary TEXT NOT NULL
)"""
STATES = {"ACTIVE", "INACTIVE", "EXPIRED", "REVOKED", "FAILED", "INITIATED", "INITIALIZING"}
SIGNALS = (
    ("youtube_quota", r"quotaexceeded|youtube.{0,60}quota|quota.{0,60}youtube|exceeded your .{0,30}quota"),
    ("daily_limit", r"dailylimitexceeded|daily (?:usage )?limit"),
    (
        "billing",
        r"insufficient (?:credit|balance)|out of credits|billing|payment required|plan limit|usage limit|no credits|credits exhausted",
    ),
    ("rate_limit", r"ratelimitexceeded|rate.limit|too many requests"),
    ("quota", r"quota|resource_exhausted"),
    ("invalid_grant", r"invalid.grant|token has been expired or revoked"),
    ("revoked", r"revoked|revocation"),
    ("expired", r"expired|expiration|token_expired"),
    ("refresh_failed", r"refresh.{0,45}(?:failed|error|invalid)|(?:failed|unable) to refresh"),
    ("reconnect", r"reauth|re.authenticat|reconnect|inactive connected account|account is not active"),
    (
        "scope",
        r"insufficientpermissions|insufficient.{0,30}scopes?|insufficient authentication|access.token.scope.insufficient|missing scope",
    ),
    (
        "invalid_credentials",
        r"invalid.credentials|invalid.token|invalid authentication|invalid api key|unauthenticated|autherror|login required|access token.{0,30}invalid",
    ),
    (
        "api_disabled",
        r"accessnotconfigured|service_disabled|has not been used in project|api.{0,16}disabled",
    ),
    (
        "no_channel",
        r"youtubesignuprequired|channelnotfound|channelclosed|channelsuspended|no youtube channel",
    ),
    ("region", r"region.{0,30}(?:block|unavailable|restrict)|country.{0,25}(?:restrict|not supported)"),
    (
        "account_missing",
        r"(?:connected.account|connection).{0,40}(?:not.found|does not exist|not exist|not available)",
    ),
    (
        "tool_unavailable",
        r"tool.{0,30}(?:not.found|not available|disabled|deprecated)|invalid tool|version.{0,20}not.found",
    ),
    (
        "validation",
        r"invalid.parameter|invalid.argument|invalid.filter|invalidpart|invalid.value|validation error|invalid.request|missing required|extra inputs|input should",
    ),
    ("forbidden", r"forbidden|permission.denied|unauthorized|access denied"),
    ("timeout", r"timeout|timed.out|deadline.exceeded"),
    ("network", r"connection.error|connection refused|connection reset|name resolution|connecterror"),
    ("upstream", r"internal (?:server )?error|backenderror|service.unavailable|bad gateway"),
)


def classify(payload):
    """Match only known signals. No fragments of an arbitrary response leave here."""
    if isinstance(payload, Exception):
        payload = [
            type(payload).__name__,
            str(payload),
            getattr(payload, "body", None),
            {"status_code": getattr(payload, "status_code", None)},
        ]
    sample = json.dumps(payload, default=str, ensure_ascii=False)[:50000].lower().replace('\\"', '"')
    code = re.search(
        r'(?:\bhttp(?:/\d(?:\.\d)?)?|\b(?:status(?:.code)?|code|error)|\bresponse)\b[": =_-]{1,10}([45]\d\d)\b',
        sample,
    )
    result = {"reason": "unclassified"}
    markers = [
        known
        for known in (
            "quotaExceeded",
            "dailyLimitExceeded",
            "youtube.quota",
            "youtube/v3",
            "rateLimitExceeded",
            "userRateLimitExceeded",
            "insufficientPermissions",
            "invalid_grant",
            "invalidCredentials",
            "accessNotConfigured",
            "authError",
            "invalidParameter",
            "invalidFilters",
            "youtubeSignupRequired",
            "UNAUTHENTICATED",
            "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
            "RESOURCE_EXHAUSTED",
        )
        if known.lower() in sample
    ]
    if markers:
        result["signals"] = markers
    if code:
        result["http"] = int(code[1])
    for key, pattern in SIGNALS:
        if re.search(pattern, sample):
            result["reason"] = key
            break
    return result


def connection(api, cfg):
    items = api.connected_accounts.list(toolkit_slugs=["youtube"], user_ids=[cfg["uid"]]).items
    for acc in items:
        if acc.user_id == cfg["uid"] and acc.id == cfg["ca"]:
            state = getattr(acc.status, "value", acc.status)
            out = {"state": state if state in STATES else "unknown"}
            if getattr(acc, "status_reason", None):
                out.update(classify(acc.status_reason))
            return out
    return {"state": "not_listed"}


def history(api, cfg, failed, now):
    # The log endpoint is read-only. Restrict it to this binding, tool and time span.
    logs = api.logs.search(
        limit=24,
        filters=[
            {"field": "connected_account_id", "operator": "==", "value": cfg["ca"]},
            {"field": "tool_slug", "operator": "==", "value": TOOL},
        ],
        time_range={"from": (min(r["changed"] for r in failed) - 360) * 1000, "to": now * 1000},
    ).logs
    result = []
    for row in failed:
        matches = [
            entry
            for entry in logs
            if abs(entry.timestamp.timestamp() - row["changed"]) <= 300
            and getattr(entry.status, "value", entry.status) == "failed"
        ]
        if not matches:
            result.append({"reason": "no_matching_failure"})
            continue
        entry = min(matches, key=lambda e: abs(e.timestamp.timestamp() - row["changed"]))
        evidence = classify(entry.message)
        try:
            detail = api.logs.get(entry.id)
            more = classify([detail.message, detail.data])
            if more["reason"] != "unclassified":
                evidence.update(more)
            elif "http" in more:
                evidence["http"] = more["http"]
        except Exception:  # noqa: BLE001 - summary may be available without full logs
            evidence["detail_unavailable"] = True
        result.append(evidence)
    return result


def run(cfg, failed, now):
    try:
        api = yt.client(timeout=20.0)
    except Exception as exc:  # noqa: BLE001 - SDK errors can include credentials
        return {"client": classify(exc)}
    out = {}
    try:
        out["connection"] = connection(api, cfg)
    except Exception as exc:  # noqa: BLE001
        out["connection"] = classify(exc)
    try:
        out["history"] = history(api, cfg, failed, now)
    except Exception as exc:  # noqa: BLE001
        out["log_search"] = classify(exc)
    try:
        actual, _ = yt.channel(api, cfg)
        out["channel_check"] = {"reason": "ok" if actual == cfg["channel"] else "mismatch"}
    except yt.Issue as exc:
        out["channel_check"] = getattr(exc, "diagnosis", {"reason": "channel_response"})
    except Exception as exc:  # noqa: BLE001
        out["channel_check"] = classify(exc)
    return out


def check():
    """Run once per failed preflight, without changing any job or publishing."""
    from . import shorts_queue as queue
    from . import telegram_bot as tg

    owner = tg.owner()
    if not owner or queue.dry_run():
        return
    now = int(time.time())
    with queue.database() as c:
        cfg = c.execute(
            "SELECT * FROM yt_settings WHERE owner=? AND channel IS NOT NULL AND paused=0", (owner,)
        ).fetchone()
        if not cfg:
            return
        cfg = dict(cfg)
        failed = c.execute(
            """SELECT id,changed,reason FROM yt_jobs
              WHERE owner=? AND channel=? AND state='failed' AND changed>=?
              ORDER BY changed DESC LIMIT 5""",
            (owner, cfg["channel"], now - 7 * 86400),
        ).fetchall()
        if not failed or failed[0]["reason"] not in ("channel", "provider"):
            return
        if c.execute(
            "SELECT 1 FROM yt_diagnosis WHERE owner=? AND job=? AND checked>?",
            (owner, failed[0]["id"], now - 86400),
        ).fetchone():
            return
        if c.execute(
            """SELECT 1 FROM yt_jobs WHERE owner=? AND channel=? AND
             (state IN ('preparing','sending') OR (state='queued' AND due<=?) OR
             (state='done' AND changed>=?))""",
            (owner, cfg["channel"], now + 300, failed[0]["changed"]),
        ).fetchone():
            return
    report = run(cfg, failed, now)
    report["failed_msk"] = [
        {"at": queue.stamp(r["changed"]), "stage": r["reason"] if r["reason"] in queue.ERRORS else "other"}
        for r in failed
    ]
    report["checked_msk"] = queue.stamp(now)
    if tg.owner() != owner:
        return
    with queue.database() as c:
        c.execute(
            """INSERT OR REPLACE INTO yt_diagnosis(owner,job,checked,summary)
             SELECT owner,?,?,? FROM yt_settings WHERE owner=? AND channel=? AND ca=?""",
            (failed[0]["id"], now, json.dumps(report), owner, cfg["channel"], cfg["ca"]),
        )
