"""LegacyOverhaul (LO) EgoNet channel — POST /lo/<physics>/<route>/.../...

The LO DLL talks to this route directly instead of each player's local
dr2server: raw EgoNet binary in, raw EgoNet binary out, the player's
``dr3_`` token in ``X-EgoNet-SessionID``, and the run's physics model
(``orig``/``rev``/``sim``/``epm``) as the first path segment — or ``all``, the
read-only merged-board path that answers only board + ghost reads (the All
tab). The second segment is
the route: ``clubs`` (real club traffic), ``mod`` (LO-content runs),
``mirror`` (copies of official dailies/weeklies/monthlies/TT runs) and
``lobby`` (custom-lobby results, DLL 0.7.41+) — all four are dispatched and
recorded identically (the dispatch never branches on the route). A mirror copy
lands in the same best_times /
stage_runs rows as its original, and the web-side dedupe (same-ms best
absorption + same-slot stage-run collapse) keeps dual-path players from
double-filing. The response shape
mirrors dr2server/httpd.py::_handle_egonet_rpc (X-EgoNet-Result +
X-EgoNet-Catalogue-Version headers over a text/html body).

Each token gets one cached RpcDispatcher per worker process; its REST calls
loop back to this same app (127.0.0.1:8001), so no local server is involved.
Sync gunicorn workers handle one request at a time, so the shared per-token
dispatcher needs no locking beyond the cache swap below.

Per-dispatcher stage-detail ingestion: the LO DLL forwards club-stage
DataMining StageEnded snapshots to this route (the player's local server never
sees them), so each dispatcher carries a StageDetailBuffer whose snapshot half
comes from DataMining.DataEvent and whose RPC half comes from the challenge's
StageComplete — merged records post back to /api/game/stage-detail, giving
direct /lo/ players the same stage_runs rows (input/camera/tyres, personal
bests) as local-server players.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

from flask import Blueprint, Response, g, jsonify, request

from . import csrf
from .models import GameToken, TTLeaderboardId

lo_bp = Blueprint("lo", __name__)

PHYSICS_VALUES = ("orig", "rev", "sim", "epm")
# The merged-board read path (/lo/all/): serves the All tab's TT boards +
# ghost downloads only — nothing is ever posted there (the guard in
# lo_egonet rejects any non-read-only method, so a run can never file under
# 'all').
ALL_PHYSICS = "all"
# The only methods /lo/all/ answers (read-only by contract with the LO DLL).
_ALL_READONLY_METHODS = frozenset({
    "RaceNetLeaderboard.GetLeaderboardEntries",
    "RaceNetLeaderboard.GetFriendsEntries",
    "GhostCar.Download",
    "TimeTrial.GetLeaderboardId",
})
# The board reads that can carry the reply X-LO-Board header (the features
# DR3 actually applied to that board — DLL 0.7.50+ feature-detects from it).
_BOARD_METHODS = frozenset({
    "RaceNetLeaderboard.GetLeaderboardEntries",
    "RaceNetLeaderboard.GetFriendsEntries",
    "Clubs.GetChampionshipLeaderboard",
    "Clubs.GetChampionshipFriendsLeaderboard",
})
_CATALOGUE_VERSION = "1.18.0"
_LOOPBACK_API = os.environ.get("DR3_LOOPBACK_API", "http://127.0.0.1:8001")
_DISPATCHER_TTL_S = 300.0
_DISPATCHER_MAX = 256

# token -> (RpcDispatcher, created_wall_ts)
_dispatcher_cache: Dict[str, Tuple[Any, float]] = {}
_cache_lock = threading.Lock()


def _sanitize_egonet_value(value: Any) -> Any:
    """Recursively strip None values (mirrors httpd._sanitize_egonet_value)."""
    if isinstance(value, dict):
        return {k: _sanitize_egonet_value(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_sanitize_egonet_value(v) for v in value if v is not None]
    return value


def _egonet_response(body: bytes, result: str,
                     board_features: Optional[str] = None) -> Response:
    headers = {
        "X-EgoNet-Result": result,
        "X-EgoNet-Catalogue-Version": _CATALOGUE_VERSION,
    }
    if board_features:
        # The board features DR3 actually applied to this reply — a
        # request-order subset of the X-LO-Board request list (DLL 0.7.50+
        # reads it back; older DLLs ignore it, like the other X-EgoNet-*
        # headers).
        headers["X-LO-Board"] = board_features
    return Response(
        body,
        status=200,
        content_type="text/html",
        headers=headers,
    )


def _lo_debug_dump(method: str, physics: Any, route: str, user: Any,
                   status: str, req: Any = None, resp: Any = None,
                   note: str = "") -> None:
    """Env-gated JSONL dump of /lo/ request + response bodies.

    Enable with DR3_LO_DEBUG=1 (path from DR3_LO_DEBUG_FILE, default
    <cwd>/lo_debug.jsonl). Long strings (ghost blobs etc.) are truncated so a
    single line stays grep-able. The dump must never break a request — every
    failure is swallowed."""
    try:
        if os.environ.get("DR3_LO_DEBUG", "").strip() in ("", "0"):
            return

        def _trunc(value: Any) -> Any:
            if isinstance(value, str) and len(value) > 1000:
                return value[:200] + f"...[truncated {len(value)} chars]"
            if isinstance(value, dict):
                return {k: _trunc(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [_trunc(v) for v in value]
            if isinstance(value, (bytes, bytearray)):
                # Ghost blobs etc. — raw bytes are not human-readable and would
                # bloat the line; keep only the size.
                return f"<{len(value)} bytes>"
            # EgoNet scalar wrappers (egonet.Timestamp/UInt8/UInt16/UInt32/
            # Int64) carry no __str__/__repr__, so json.dumps(default=str)
            # would emit "<... object at 0x...>"; unwrap the .value slot.
            if not isinstance(value, (bool, int, float, str)) \
                    and hasattr(value, "value"):
                return _trunc(value.value)
            return value

        path = os.environ.get("DR3_LO_DEBUG_FILE", "").strip() \
            or os.path.join(os.getcwd(), "lo_debug.jsonl")
        rec: Dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "user": user,
            "physics": physics,
            "route": route,
            "method": method,
            "status": status,
        }
        if req is not None:
            rec["req"] = _trunc(req)
        if resp is not None:
            rec["resp"] = _trunc(resp)
        if note:
            rec["note"] = note
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass


def _get_dispatcher(token: str) -> Any:
    from dr2server.api_client import UpstreamClient
    from dr2server.dispatcher import RpcDispatcher
    from dr2server.stage_detail import StageDetailBuffer

    now = time.time()
    with _cache_lock:
        entry = _dispatcher_cache.get(token)
        if entry is not None and now - entry[1] < _DISPATCHER_TTL_S:
            return entry[0]
        if len(_dispatcher_cache) >= _DISPATCHER_MAX:
            oldest = min(_dispatcher_cache, key=lambda k: _dispatcher_cache[k][1])
            _dispatcher_cache.pop(oldest, None)
        api_client = UpstreamClient(_LOOPBACK_API, api_token=token)
        # telemetry=None is final here: both _warn_no_telemetry call sites in
        # the dispatcher guard on it, so these dispatchers can never emit that
        # notice (there is no UDP run on the web server by design).
        dispatcher = RpcDispatcher(None, api_client=api_client)

        def _send(record: Dict[str, Any]) -> None:
            # Merged StageEnded + StageComplete record. The local server's twin
            # (httpd._emit_stage_detail) applies PostTime-stash fixes that do
            # not apply here: club rows carry their own splits/distance, and a
            # run's PostTime files its best over REST on its own — even for the
            # mirror-route TT snapshots that DO route through /lo/ (their
            # category rides along in the PostTime, not this record).
            api_client.record_stage_detail(record)

        dispatcher.stage_detail = StageDetailBuffer(_send)
        _dispatcher_cache[token] = (dispatcher, now)
        return dispatcher


def parse_lo_version(user_agent: str) -> Optional[Tuple[int, ...]]:
    """The installed LO version from the agreed User-Agent suffix.

    LO reports ``User-Agent: Legacy Overhaul/<installed version>`` (agreed
    2026-12-27): public releases are two-part (``0.96``) and build builds
    three-part (``0.7.44`` == public v0.95).  Absent / unparseable → None —
    callers must treat that as "unknown version", i.e. NOT capable of the
    new keys.
    """
    m = re.search(r"Legacy Overhaul/(\d+(?:\.\d+)*)", user_agent or "")
    if not m:
        return None
    try:
        return tuple(int(p) for p in m.group(1).split(".")[:3])
    except ValueError:
        return None


def parse_path_lo_version(rest: str) -> Optional[Tuple[int, ...]]:
    """The DLL version the LO DLL stamps into the EgoNet URL path.

    Every EgoNet request arrives as ``/lo/<physics>/<route>/<dll version>/
    <game rev>/<game version>/<platform>`` (live: ``.../clubs/0.7.46/RP17/
    1.18.0/STEAM/``).  The DLL assembles the URL itself, so the third
    segment is the authoritative DLL version — released builds send the
    game's own ``Codemasters-Egonet`` User-Agent, which carries no LO
    version at all (the LO suffix on EgoNet routes only starts with DLL
    0.7.49).  Build builds append a ``-suffix`` (``0.7.36-cl1``).
    Unparseable segment (placeholder, malformed) → None.
    """
    parts = (rest or "").split("/")
    if len(parts) < 3:
        return None
    seg = parts[2].split("-", 1)[0]
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", seg)
    if not m:
        return None
    v = tuple(int(g) for g in m.groups())
    # DLL versions are 0.x.y — reject anything else (test placeholders like
    # 1.0.0, the game's own 1.18.0 segment on a malformed path, ...).
    return v if v[0] == 0 else None


def _tt_lb_prepopulate(dispatcher: Any, payload: Dict[str, Any]) -> None:
    """Recover the 4-tuple for a time-trial board id on a dispatcher that did
    not serve the GetLeaderboardId call. The two calls can land in different
    gunicorn workers (the per-token dispatcher cache is per-process) and the
    14M-band ids are non-reversible hashes, so a worker that missed the id
    call cannot decode the board fetch on its own — without this lookup it
    falls through to club/challenge decoding and answers an empty board. The
    mapping rows are written by /api/game/time-trial-leaderboard-id."""
    raw = payload.get("LeaderboardId") or payload.get("leaderboard_id")
    if raw is None:
        return
    lb_id = getattr(raw, "value", raw)
    if not isinstance(lb_id, int) or lb_id in dispatcher._tt_lb_map:
        return
    row = TTLeaderboardId.query.filter_by(leaderboard_id=lb_id).first()
    if row is not None:
        dispatcher._tt_lb_map[lb_id] = (row.vclass, row.track,
                                        row.conditions, row.category)


@lo_bp.route("/lo/<path:rest>", methods=["POST"])
@csrf.exempt  # type: ignore[untyped-decorator]
def lo_egonet(rest: str):
    from dr2server.egonet import decode_stream, encode_stream

    parts = rest.split("/")
    physics = parts[0].lower() if parts else ""
    route = parts[1].lower() if len(parts) > 1 else ""
    if physics not in PHYSICS_VALUES and physics != ALL_PHYSICS:
        physics = None

    method = request.headers.get("X-EgoNet-Function", "")
    token = request.headers.get("X-EgoNet-SessionID", "")
    gt = GameToken.query.filter_by(token=token).first() if token else None
    if gt is None or gt.revoked_at is not None:
        _lo_debug_dump(method, physics, route, None, "401",
                       note="invalid-or-revoked-token")
        return jsonify({"ok": False, "error": "invalid token"}), 401
    g.game_user = gt.user

    if physics == ALL_PHYSICS and method not in _ALL_READONLY_METHODS:
        # /lo/all/ is read-only by contract — the All tab only fetches boards
        # and ghosts. Reject anything else loudly so a DLL bug can never file
        # a run under 'all'.
        _lo_debug_dump(method, physics, route, gt.user.username, "1",
                       note="all-physics-path-is-read-only")
        return _egonet_response(
            encode_stream({"Error": "/lo/all/ is read-only"}), "1")

    payload = decode_stream(request.get_data())
    if set(payload) == {"raw_base64"}:
        # Not a vdic stream — nothing to dispatch.
        _lo_debug_dump(method, physics, route, gt.user.username, "1",
                       req={"raw_base64": True})
        return _egonet_response(encode_stream({}), "1")

    dispatcher = _get_dispatcher(token)
    dispatcher._current_physics = physics
    # LO version signals — stamped per request because the dispatcher is
    # cached per token across requests and workers: they drive which
    # version-gated keys the served challenge carries.
    #  - DLL version from the URL path (authoritative: the DLL assembles the
    #    URL and stamps its own version; the released builds' UA is the
    #    game's Codemasters-Egonet string with no LO version)
    #  - User-Agent suffix (Legacy Overhaul/<version> — fallback when the
    #    path segment is unparseable; from DLL 0.7.49 on it is the primary
    #    signal on the web routes)
    dispatcher._current_dll_version = parse_path_lo_version(rest)
    dispatcher._current_lo_version = parse_lo_version(
        request.headers.get("User-Agent", ""))
    # X-LO-Board request header (DLL 0.7.50+): the board features this build
    # can render ("stage, class, splits, all"), kept in sent order because
    # the reply lists the applied subset in the same order. The board
    # handlers stash the subset they actually apply in _lo_board_reply;
    # reset first so a cached dispatcher never answers with a stale header.
    dispatcher._lo_board_features = [
        f.strip().lower() for f in
        request.headers.get("X-LO-Board", "").split(",") if f.strip()]
    dispatcher._lo_board_reply = None
    if method in ("RaceNetLeaderboard.GetLeaderboardEntries",
                  "RaceNetLeaderboard.GetFriendsEntries"):
        _tt_lb_prepopulate(dispatcher, payload)
    if method == "DataMining.DataEvent":
        # The DLL forwards club-stage StageEnded snapshots here — feed the
        # buffer's snapshot half; its RPC half arrives with the challenge's
        # StageComplete (mirror runs forward their real game StageComplete too,
        # DLL 0.7.43+). Stamp the run's physics model and /lo/ route onto the
        # snapshot itself as well — they are the only guaranteed carriers, so a
        # snapshot-only flush can never file its best-time follow-up under
        # 'orig' no matter the mode driven, and the web side labels lobby-route
        # runs from the route (their snapshots carry no challenge_type). From
        # LO 0.7.47 on the DLL also sends X-LO-Game-Mode on every /mod/ and
        # /mirror/ request — stamp it too so the web side can label the run
        # directly instead of falling back to the PostTime-category heuristic
        # (absent = pre-0.7.47 or the switch off; the web ignores unknown
        # values rather than guessing).
        _stats = payload.get("Statistics")
        _data = _stats.get("Data") if isinstance(_stats, dict) else None
        if (isinstance(_data, dict)
                and str(_data.get("event", "")) == "StageEnded"
                and isinstance(_data.get("keys"), list)
                and isinstance(_data.get("values"), list)):
            # A real model only — 'all' never reaches here (read-only guard)
            # and must in no case be stamped onto a run record.
            if physics in PHYSICS_VALUES:
                _data["keys"].append("physics")
                _data["values"].append(physics)
            if route:
                _data["keys"].append("source_route")
                _data["values"].append(route)
            _game_mode = request.headers.get("X-LO-Game-Mode", "")
            if _game_mode:
                _data["keys"].append("game_mode")
                _data["values"].append(_game_mode)
        dispatcher.feed_datamining_event(payload)
    try:
        result = dispatcher.dispatch(method, payload)
    except Exception as exc:  # never let a handler crash surface as an HTML 500
        print(f"[LO] dispatch failed for {method} (user={gt.user.username}): {exc}")
        _lo_debug_dump(method, physics, route, gt.user.username, "1",
                       req=payload, note=f"dispatch failed: {exc}")
        return _egonet_response(encode_stream({}), "1")

    if isinstance(result, bytes):
        # Raw upstream template — relay untouched.
        _lo_debug_dump(method, physics, route, gt.user.username, "0",
                       req=payload, resp={"raw_relay_bytes": len(result)})
        return _egonet_response(result, "0")

    if result.get("stub"):
        # Unhandled methods still answer with a SUCCESS code: the client
        # treats X-EgoNet-Result=1 as a fatal "server unavailable".
        result = {"ok": True, "Accepted": True}
    result = _sanitize_egonet_value(result)
    status = str(result.get("result_code", "0" if result.get("ok") else "1"))
    if "ok" in result:
        del result["ok"]
    if "result_code" in result:
        del result["result_code"]
    _lo_debug_dump(method, physics, route, gt.user.username, status,
                   req=payload, resp=result)
    if method in _BOARD_METHODS:
        return _egonet_response(encode_stream(result), status,
                                board_features=dispatcher._lo_board_reply)
    return _egonet_response(encode_stream(result), status)
