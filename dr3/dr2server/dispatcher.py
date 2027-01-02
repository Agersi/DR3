from __future__ import annotations

import base64
import calendar
import hashlib
import secrets
import time
from datetime import datetime
from threading import RLock, Thread
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from .account_store import AccountStore
from .api_client import UpstreamClient
from .egonet import Int64, Timestamp, UInt16, UInt32, UInt8
from .game_data import (
    Location, Track, Vehicle, VehicleClass, VEHICLES,
    CONFIRMED_VEHICLE_CLASS_IDS,
    default_stage_conditions_for_location,
    STAGE_CONDITIONS_LABELS, surface_degrad_for_level, service_area_for_level,
    RX_DRYING_TIME, RX_GRID_ENTRANTS, RX_SVC_SETTINGS_ID,
    rallycross_stage_plan,
)
from .models import (
    Challenge, Club, CompDamage, EntryWindow, Event, LeaderboardEntry,
    Reward, Stage, StageBeginRequest, StageCompleteRequest, TierReward, _val,
)
from .stage_limits import split_count_for_limit, split_count_for_track, stage_limit_ms
from .telemetry import PENALTY_JUMP_S, StageRun, scale_segments_to_total


Handler = Callable[[Dict[str, Any]], Union[Dict[str, Any], bytes]]

# Same floor as the in-run jump detection (telemetry.PENALTY_JUMP_S), in ms —
# one constant governs both penalty sources.
PENALTY_FLOOR_MS = int(PENALTY_JUMP_S * 1000)

# Multi-lap stages: max |reported total - sum of per-lap clocks| (ms) for the
# claimed lap set to be trusted. Clock drift is sub-second; a real report-time
# addition (service over-time) stays far below one lap; a MISSING lap opens a
# gap of at least a full lap (~45s on the shortest circuit), so anything above
# this means telemetry dropped laps and must not be turned into a penalty.
_MULTI_LAP_SUM_TOL_MS = 30_000

# Sentinel to indicate the handler returned raw EgoNet binary bytes
# that should be sent directly without re-encoding.
RAW_BINARY_MARKER = "__raw_binary__"

# How long PostTime splits wait for the StageComplete that hands them to the
# stage_runs merge feed. Max stage time limit is 30 min, but a quit between
# PostTime and StageComplete leaves nothing to hand over — 120 s covers any
# real finish while bounding the stash.
_POSTTIME_SPLITS_TTL_S = 120.0

# Fallback AccountId for local-only mode (no api_client, so no web username
# to derive an ID from). Local-only has no cross-player leaderboards, so the
# value just needs to be a stable, valid si64.
_FALLBACK_ACCOUNT_ID: int = 259912747194382660


def stable_account_id(username: str) -> int:
    """Derive a stable si64 AccountId from a web username.

    Used at Login.Login and on every leaderboard Presence row so the game's
    own-row check (local AccountId == row.AccountRef) succeeds naturally
    without per-row special-casing. SHA-256 truncated to 63 bits keeps the
    value positive in si64; collision odds are ~1 in 2**63.

    Returns 0 for the empty string.
    """
    if not username:
        return 0
    digest = hashlib.sha256(username.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF


def _apply_rallycross_stage_format(stage: Stage, stage_type: int, laps: int) -> Stage:
    """Give a Stage the lapped-race shape every RaceNet rallycross stage had.

    The rally shape (StageType 0, NumberLaps 0) on an RX circuit crashes the
    game on load.  See game_data.rallycross_stage_plan for the source values.
    """
    stage.stage_type = stage_type
    stage.number_laps = laps
    stage.has_service_area = True
    stage.svc_settings_id = RX_SVC_SETTINGS_ID
    stage.surface_degrad = 0.0
    stage.drying_time = RX_DRYING_TIME
    return stage


def _stable_int_id(string_id: str, base: int = 100000, offset: int = 0) -> int:
    """Derive a stable positive integer ID from a string identifier.

    Uses md5 so the same string ALWAYS produces the same integer across
    process restarts (Python's built-in hash() is randomized per-process).
    The result is kept well within 31-bit signed range to avoid EgoNet
    encoding issues.

    Callers must pass a CONSTANT offset (never a list position): the game
    caches these IDs between requests, so an ID that changes when the club/
    event list is reordered or a new entry appears makes cached lookups miss
    and serve the wrong board/event.
    """
    import hashlib
    h = int.from_bytes(hashlib.md5(string_id.encode()).digest()[:4], "little")
    return base + (h % 90000) + offset

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "data" / "upstream_templates"


# Vehicle ID -> default LiveryId, from upstream GetInventory responses
# (template snapshot + live capture 2026-10-29).  Livery IDs are per-paint-job
# catalog ids: any real (vehicle, livery) pair is valid for every account, so
# pairs captured from one inventory work for all.  The game requires a
# non-zero LiveryId that belongs to the VehicleId — a zero/unknown id makes it
# dereference NULL when preparing the next stage (crash at +0x106590).
_LIVERY_FOR_VEHICLE: Dict[int, int] = {
    382: 2906, 385: 3501, 389: 2907, 393: 2916, 394: 2924, 395: 3511,
    396: 2923, 399: 2921, 400: 2918, 401: 2912, 468: 2929, 469: 3473,
    470: 2927, 471: 2919, 472: 3052, 477: 2908, 478: 2915, 479: 2911,
    480: 2917, 482: 3437, 483: 2904, 484: 2905, 485: 2689, 490: 2705,
    502: 2820, 504: 2820, 511: 2951, 513: 3079, 514: 3389, 527: 2891,
    529: 2892, 530: 2893, 531: 2894, 532: 2897, 533: 2898, 534: 2899,
    535: 3050, 536: 2910, 537: 2914, 538: 2926, 541: 2938, 543: 3321,
    547: 2949, 548: 2950, 550: 2953, 554: 3358, 555: 3359, 556: 3360,
    557: 3379, 558: 3362, 559: 3363, 560: 3364, 561: 3365, 562: 3366,
    563: 3367, 564: 3673, 565: 3369, 566: 3370, 567: 3410, 569: 3701,
    570: 3374, 571: 3462, 572: 3475, 573: 3484, 574: 3485, 575: 3494,
    576: 3513, 577: 3654, 578: 3690, 579: 3719, 580: 3711, 581: 3713,
    582: 3722, 585: 3765, 586: 3767, 587: 3770, 588: 3763, 589: 3772,
    590: 3764, 593: 3774, 597: 3779, 600: 3874,
}

# The game's internal rallycross tyre representation starts at compound 13
# (observed on RX stages; rally compounds stay below it).  Such values are
# invalid on rally cars: restoring them into a Progress entry makes the client
# crash when loading the next stage or opening the Tires UI.
_RX_TYRE_COMPOUND_MIN = 13

_RX_VEHICLE_CLASSES = frozenset({
    VehicleClass.RX_SUPER_1600, VehicleClass.CROSS_KART,
    VehicleClass.GROUP_B_RX, VehicleClass.RX2,
    VehicleClass.RX_SUPERCARS, VehicleClass.RX_SUPERCARS_2019,
})


# Official-challenge (Events page) values observed in the real upstream
# GetChallenges capture (data/upstream_templates/RaceNetChallenges_GetChallenges.bin,
# decoded 2026-08-03). The game localizes the lng_* keys into "Daily Challenge"
# etc. and groups tiles by Category: 1=daily, 2=weekly, 3=monthly, 4=special.
_OFFICIAL_NAME_KEYS: Dict[str, str] = {
    "daily": "lng_daily_challenge",
    "weekly": "lng_weekly_challenge_header",
    "monthly": "lng_monthly_challenge_header",
}
_OFFICIAL_CATEGORY: Dict[str, int] = {"daily": 1, "weekly": 2, "monthly": 3}
_OFFICIAL_CATEGORY_SPECIAL = 4
# MaxEventCredits per period, taken from representative non-AI challenges in
# the same capture (daily 937167, weekly 937154, monthly 937098).
_OFFICIAL_MAX_CREDITS: Dict[str, int] = {
    "daily": 3500, "weekly": 70600, "monthly": 130900,
}


def _load_template(method: str) -> Optional[bytes]:
    """Load a captured upstream binary response template for the given method."""
    safe_name = method.replace(".", "_") + ".bin"
    path = TEMPLATE_DIR / safe_name
    if path.is_file():
        return path.read_bytes()
    return None


class RpcDispatcher:
    def __init__(
        self,
        account_store: AccountStore,
        api_client: Optional[UpstreamClient] = None,
    ) -> None:
        self.account_store = account_store
        self.api_client = api_client
        # UDP telemetry listener (dr2server.telemetry.TelemetryListener), set by
        # the host (dr3_app) after construction; None when telemetry is off or
        # its port could not be bound. Used to derive real per-segment splits
        # from a just-driven run on club StageComplete / TimeTrial.PostTime.
        self.telemetry: Optional[Any] = None
        # Per-stage run detail merge buffer (dr2server.stage_detail), set by the
        # host (httpd.App) after construction; None in standalone capture-only
        # usage. Club StageCompletes feed its RPC half here; the StageEnded
        # snapshot half is fed from httpd under the same key.
        self.stage_detail: Optional[Any] = None
        # Wall-clock (time.time()) of the most recent stage begin / time-trial
        # circuit load; take_run_since() claims the UDP run started after it, so
        # a just-driven stage is matched to its own run and never to an older one.
        self._telemetry_arm_wall: float = 0.0
        # One-shot notice flag: splits fell back because no UDP data ever
        # arrived (port bound but the game/SimHub isn't sending here).
        self._telemetry_nodata_warned: bool = False
        # Toggle for diagnostic prints emitted alongside state transitions.
        # The GUI sets this from config["verbose_logging"]; default off so
        # released builds stay quiet unless a user opts in for support.
        # The same checkbox also gates request-capture saving (App.capturing
        # in httpd.py) — ON: captures + extra diagnostics, OFF: neither.
        self.verbose_logging: bool = False
        # Maps numeric challenge_id -> web event_id string, populated when
        # clubs are fetched from the API.
        self._challenge_event_map: Dict[int, str] = {}
        # Maps the per-sub-event challenge_id of a multi-event championship to
        # its sub-event index (0-based).  Only populated for multi-event
        # championships; single-event challenges are absent (index 0).
        self._challenge_subevent_map: Dict[int, int] = {}
        # Maps numeric challenge_id -> the local stage index of the most recent
        # StageBegin for that challenge in this session. Used to resolve the
        # wrecked stage on terminal-damage close-outs (see _dnf_skip_plan).
        # Keyed by (challenge_id, sub_index): a #39 single-challenge id serves
        # every leg of the championship, so the leg must be part of the key.
        self._last_begin_stage: Dict[tuple, int] = {}
        # Club stages currently being driven: (challenge_id, sub_index,
        # stage_index) -> track_id. The game fires TimeTrial.PostTime after
        # every completed CLUB stage too (identical payload shape to a real
        # time trial); while one of these is open a PostTime on the same track
        # is that stage's — it still records the best + ghost, but must not
        # claim the UDP run: the club StageComplete path owns it and feeds its
        # splits into the same best row seconds later (#49).
        self._open_club_stages: Dict[tuple, int] = {}
        # Splits claimed by TimeTrial.PostTime, waiting for the StageComplete
        # that follows (official/TT runs are proxied — httpd's merge feed is
        # their only on-ramp to stage_runs). vehicle_id -> (wall_ts, splits);
        # entries expire after _POSTTIME_SPLITS_TTL_S.
        self._pending_posttime_splits: Dict[int, tuple] = {}
        # Measured per-run distance (int metres) from the same PostTime UDP
        # claim — time trials send no StageComplete RPC, so without this their
        # stage_runs row has no distance channel at all. Same key/TTL as splits.
        self._pending_posttime_distance: Dict[int, tuple] = {}
        # Penalties (ms) detected on the same PostTime UDP claim — official/TT
        # runs get no penalty decomposition anywhere else, so this stash is
        # their only route to a stage_runs row. Same key/TTL as splits.
        self._pending_posttime_penalty: Dict[int, tuple] = {}
        # Guards MULTI-STEP access to the shared maps above/below (iteration,
        # sweep+set clusters, snapshot swap): ThreadingHTTPServer serves each
        # game request in its own thread. A single-key dict get/set is atomic
        # under the GIL and needs no lock; anything that walks a map or updates
        # it across several statements must hold this.
        self._state_lock = RLock()
        # Challenge ids served as ONE challenge carrying ALL legs of the
        # championship in Events[] (#39 experiment, gated by the event setting
        # ``single_challenge``).  For these ids the game addresses stages with
        # EventIndex = leg index; per-leg ids (base + active) are absent here.
        self._multi_event_challenges: set = set()
        # Maps numeric club_id -> web club_id string
        self._club_id_map: Dict[int, str] = {}
        # Maps time-trial LeaderboardId -> (vclass, track, conditions, category) tuple
        self._tt_lb_map: Dict[int, tuple] = {}
        # Physics model of the run being served (orig/rev/epm), set per request
        # by the /lo/ EgoNet channel from its path prefix before dispatch; None
        # on the local-server path (the loopback flow carries no physics).
        # Forwarded to stage-begin/stage-complete so the web can file + flag it.
        self._current_physics: Optional[str] = None
        # Installed LO version tuple from the User-Agent suffix (e.g. (0, 96)
        # or (0, 7, 44)), set per request by the /lo/ channel; None = no LO
        # suffix in the UA (released builds send the game's
        # Codemasters-Egonet string on the EgoNet routes — the primary
        # signal there is the path version below).  See
        # _effective_lo_version() for how the two signals combine.
        self._current_lo_version: Optional[tuple] = None
        # DLL version tuple parsed from the EgoNet URL path
        # (/lo/<physics>/<route>/<dll version>/...), set per request by the
        # /lo/ channel; None = unparseable segment.  The DLL assembles the
        # URL itself, so a parseable value is the authoritative DLL version.
        self._current_dll_version: Optional[tuple] = None
        # Board features this DLL build can render, parsed from the
        # X-LO-Board request header ("stage, class, splits, all" — DLL
        # 0.7.50+). Ordered as sent (the reply subset keeps that order);
        # empty list = no header (older DLL) = reply unchanged. Stamped per
        # request by the /lo/ channel, like the version signals above.
        self._lo_board_features: List[str] = []
        # The features DR3 actually applies to the board just served (a
        # request-order subset of _lo_board_features), stashed by the board
        # handlers for this request; the /lo/ channel turns it into the
        # reply X-LO-Board header. None/empty = no header on the reply.
        self._lo_board_reply: Optional[str] = None
        # The most recent GetLeaderboardId request — used by PostTime to
        # recover the 4-tuple (VehicleClassId is absent in PostTime params).
        self._last_tt_request: Optional[tuple] = None
        # Local player's web username, lazily resolved via api_client.test_token().
        # Used to identify the player's own row in leaderboard responses.
        self._my_username: Optional[str] = None
        # Streaming-overlay state: track the most recent event/club/vehicle the
        # player engaged with, plus a cached copy of the last clubs payload.
        # Read by StreamingWriter via get_streaming_state(); see dr2server/streaming.py.
        self._current_event_id: Optional[str] = None
        self._current_club_id: Optional[str] = None
        self._current_vehicle_id: Optional[int] = None
        # Championship-wide stage progress for the overlay (flat ordinal across
        # all sub-events, set on every StageBegin).
        self._current_stage_ordinal: Optional[int] = None
        self._current_total_stages: int = 0
        self._current_stage_name: Optional[str] = None
        # Direct overlay labels populated from DataMining.DataEvent so official
        # dailies and time trials (which have no club/event snapshot entry)
        # still get Location / Car Class / Stage Name files.
        self._current_location_name: Optional[str] = None
        self._current_car_class_label: Optional[str] = None
        self._clubs_snapshot: Optional[Dict[str, Any]] = None
        self._clubs_snapshot_ts: float = 0.0
        self._handlers: Dict[str, Handler] = {
            "Login.GetCurrentVersion": self._get_current_version,
            "Login.Login": self._login,
            "Login.Tick": self._tick,
            "DataMining.DataEvent": self._accepted,
            "RaceNet.SignIn": self._login,
            "RaceNet.CreateAccount": self._create_account,
            "RaceNet.GetTermsAndConditions": self._get_terms,
            "RaceNet.AcceptTerms": self._accept_terms,
            "RaceNet.CheckAccountLinked": self._account_linked,
            "Clubs.GetClubs": self._clubs,
            "Clubs.GetChampionshipLeaderboard":
                lambda p: self._clubs_leaderboard(p, friends=False),
            "Clubs.GetChampionshipFriendsLeaderboard":
                lambda p: self._clubs_leaderboard(p, friends=True),
            "Announcements.GetAnnouncements": self._announcements,
            "Localisation.GetStrings": self._localisation,
            "RaceNetLeaderboard.GetLeaderboardEntries":
                lambda p: self._leaderboard(p, friends=False),
            "RaceNetLeaderboard.GetFriendsEntries":
                lambda p: self._leaderboard(p, friends=True),
            "TimeTrial.GetLeaderboardId": self._time_trial_id,
            "TimeTrial.PostTime": self._post_time,
            "GhostCar.Download": self._ghost_download,
            "Status.GetNextStatusEvent": self._status,
            "Advertising.EnabledCheck": self._advertising_enabled,
            "VanityFlags.GetVanityFlags": self._vanity_flags,
            "Staff.GetStaff": self._staff,
            "RaceNetInventory.GetInventory": self._inventory,
            "RaceNetInventory.GetStore": self._template_or_stub("RaceNetInventory.GetStore", self._store),
            "RaceNetInventory.GetRewards": self._rewards,
            "RaceNetChallenges.GetChallenges": self._get_challenges,
            "RaceNetChallenges.GetChallengeRecap": self._challenge_recap,
            "RaceNetChallenges.GetStageSplits": self._stage_splits,
            "RaceNetChallenges.StageBegin": self._stage_begin,
            "RaceNetChallenges.StageComplete": self._stage_complete,
            "RaceNetCareerLadder.GetRallyTierList": self._rally_tier_list,
            "RaceNetCareerLadder.GetRallycrossTierList": self._rallycross_tier_list,
            "RaceNetCareerLadder.GetRallyChampionship": self._template_handler("RaceNetCareerLadder.GetRallyChampionship"),
            "RaceNetCareerLadder.GetRallycrossChampionship": self._template_handler("RaceNetCareerLadder.GetRallycrossChampionship"),
            "RaceNetCareerLadder.ResetRallyChampionship": self._template_handler("RaceNetCareerLadder.ResetRallyChampionship"),
            "RaceNetCareerLadder.ResetRallycrossChampionship": self._template_handler("RaceNetCareerLadder.ResetRallycrossChampionship"),
            "Repairs.GetUpgradeTuningPrices": self._template_handler("Repairs.GetUpgradeTuningPrices"),
            "Repairs.ComputeRepairCost": self._template_handler("Repairs.ComputeRepairCost"),
            # Write actions performed in the Service Area / Vehicle
            # Preparation screens.  The client VALIDATES the response body of
            # these: real upstream answers with a {"Result": 0, ...} envelope,
            # NOT the {"Accepted": true} ack most methods use.  A bare ack (or
            # the old default stub) makes the client show "LIVERY ERROR" /
            # "unknown error applying engine tuning" even with result-code 0,
            # and made the pre-fix stub emit result-code 1 (CONNECTION FAILED).
            # Response shapes captured from real upstream (159.153.126.42) —
            # see _repairs_* handlers below.
            "Repairs.SetLivery": self._repairs_set_livery,
            "Repairs.FitTuning": self._repairs_fit_tuning,
            "Repairs.PurchaseTuning": self._repairs_fit_tuning,
            "Repairs.PurchaseUpgrade": self._repairs_fit_tuning,
            "Repairs.PerformRepairs": self._repairs_perform,
            "Repairs.ApplyDamage": self._repairs_apply_damage,
            # No upstream capture yet for these; the result-0 ack clears the
            # connection-failed screen.  Revisit with a capture if the client
            # rejects the ack for a store purchase / sale.
            "RaceNetInventory.Purchase": self._accepted,
            "RaceNetInventory.Sell": self._accepted,
            "Clubs.UpdateVehicleDamage": self._accepted,
            # Challenge lifecycle acknowledgements (community Daily/Weekly/
            # Monthly events).  The stage results themselves still go through
            # RaceNetChallenges.StageBegin/StageComplete above; these bracket
            # the attempt and only need a success ack.
            "RaceNetChallenges.StartChallenge": self._challenge_start,
            "RaceNetChallenges.ResumeChallenge": self._challenge_start,
            "RaceNetChallenges.AbortChallenge": self._challenge_abort,
            # "My Team" career-ladder stage results (Career Rally / Career
            # Rallycross).  That mode keeps progress client-side, so the
            # backend call is a telemetry ack; return success so the end of a
            # career stage doesn't hit the connection-failed screen.
            "RaceNetCareerLadder.RallyStageBegin": self._accepted,
            "RaceNetCareerLadder.RallyStageComplete": self._accepted,
            "RaceNetCareerLadder.RallycrossStageBegin": self._accepted,
            "RaceNetCareerLadder.RallycrossStageComplete": self._accepted,
            "RaceNetCareerLadder.RallyChampionshipBegin": self._accepted,
            "RaceNetCareerLadder.RallycrossChampionshipBegin": self._accepted,
            "Season.Get": self._season,
            "Esports.SeasonActivityCheck": self._esports_activity,
            "Esports.EnabledCheck": self._esports_enabled,
            "Esports.ActivityCheck": self._esports_activity,
            "Esports.HasAcceptedTerms": self._esports_terms_status,
        }

    def _template_handler(self, method: str) -> Handler:
        """Return a handler that serves raw upstream binary template for the given method."""
        template = _load_template(method)

        def handler(params: Dict[str, Any]) -> Union[Dict[str, Any], bytes]:
            if template:
                return template
            return {"ok": True, "stub": True, "message": f"No template for {method}"}

        return handler

    def _template_or_stub(self, method: str, fallback: Handler) -> Handler:
        """Return template handler if a template exists, otherwise use the fallback."""
        template = _load_template(method)

        def handler(params: Dict[str, Any]) -> Union[Dict[str, Any], bytes]:
            if template:
                return template
            return fallback(params)

        return handler

    def dispatch(self, method: str, params: Dict[str, Any]) -> Union[Dict[str, Any], bytes]:
        handler = self._handlers.get(method, self._default_handler(method))
        return handler(params)

    def is_local_challenge(self, params: Dict[str, Any]) -> bool:
        raw = params.get("ChallengeId") or params.get("ChallengeID") or params.get("challenge_id")
        try:
            challenge_id = int(getattr(raw, "value", raw) or 0)
        except (TypeError, ValueError):
            return False
        if not challenge_id:
            return False
        if challenge_id in self._challenge_event_map or challenge_id in self._challenge_subevent_map:
            return True
        return 200000 <= challenge_id < 400000

    def is_local_leaderboard(self, params: Dict[str, Any]) -> bool:
        raw = params.get("LeaderboardId") or params.get("leaderboard_id")
        try:
            lb_id = int(getattr(raw, "value", raw) or 0)
        except (TypeError, ValueError):
            return False
        if not lb_id:
            return False
        if lb_id in self._tt_lb_map:
            return True
        chal_id = lb_id - 800000
        if chal_id and chal_id in self._challenge_event_map:
            return True
        if (lb_id // 10) in self._challenge_event_map \
                and self._challenge_subevent_map.get(lb_id // 10, 0) == 0:
            return True
        with self._state_lock:
            entries = [(cid, self._challenge_subevent_map.get(cid, 0))
                       for cid in self._challenge_event_map]
        for cid, sub_off in entries:
            base = cid - sub_off
            diff = lb_id - (base + 900000)
            if diff >= 0 and diff % 10_000_000 == 0:
                return True
            diff = lb_id - base * 10
            if diff >= 0:
                ei, si = divmod(diff, 1_000_000)
                if ei < 100 and si < 100:
                    return True
        return False

    def _default_handler(self, method: str) -> Handler:
        def handler(params: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "ok": True,
                "method": method,
                "stub": True,
                "message": "No concrete handler yet; request captured for analysis.",
                "echo": params,
            }

        return handler

    @staticmethod
    def _tick(params: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True}

    @staticmethod
    def _accepted(params: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "Accepted": True}

    def _challenge_start(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Event start/resume ack (StartChallenge / ResumeChallenge).

        The game fires this when the player presses Start on a club event —
        before the first stage begins.  Stamp the streaming overlay's current
        club here so Current Club.txt appears at event start instead of waiting
        for the first StageBegin.  Purely additive: if the challenge can't be
        resolved to a known club we leave the state untouched and still return
        the success ack the game expects.
        """
        raw = params.get("ChallengeId") or params.get("ChallengeID") or params.get("challenge_id")
        try:
            challenge_id = int(getattr(raw, "value", raw) or 0)
        except (TypeError, ValueError):
            challenge_id = 0
        event_id = self._resolve_event_id(challenge_id, "Start") if challenge_id else None
        if event_id:
            self._current_event_id = event_id
            for evt in self._clubs_snapshot.get("events", []) or []:
                if evt.get("id") == event_id:
                    club_id = evt.get("club_id")
                    if club_id:
                        self._current_club_id = club_id
                    break
            if self.verbose_logging:
                print(f"[STREAM] dispatcher: challenge_start set "
                      f"event_id={self._current_event_id!r} "
                      f"club_id={self._current_club_id!r}")
        return {"ok": True, "Accepted": True}

    def _challenge_abort(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """AbortChallenge ack — the player left the event, so drop the overlay's
        club context (the writer blanks the files on the next tick)."""
        self.clear_streaming_context("AbortChallenge")
        return {"ok": True, "Accepted": True}

    def _get_current_version(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "Version": 1309032,
        }

    def _create_account(self, params: Dict[str, Any]) -> Dict[str, Any]:
        username = params.get("username") or params.get("user") or params.get("name")
        password = params.get("password") or params.get("pass")
        email = params.get("email", "")
        if not username or not password:
            return {"ok": False, "error": "username and password are required"}

        try:
            account = self.account_store.create_account(username, password, email)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        return {
            "ok": True,
            "account": {
                "username": account.username,
                "email": account.email,
                "display_name": account.profile.get("display_name", account.username),
            },
        }

    def _login(self, params: Dict[str, Any]) -> Dict[str, Any]:
        username = params.get("username") or params.get("user") or params.get("email")
        password = params.get("password") or params.get("pass")
        if not username or not password:
            return {"ok": False, "error": "username and password are required"}

        account = self.account_store.authenticate(username, password)
        if not account:
            return {"ok": False, "error": "invalid credentials"}

        return {
            "ok": True,
            "session": {
                "token": secrets.token_urlsafe(24),
                "username": account.username,
            },
            "profile": account.profile,
        }

    def _get_terms(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "terms_version": "community-bootstrap-1",
            "text": "Community server terms placeholder.",
        }

    def _accept_terms(self, params: Dict[str, Any]) -> Dict[str, Any]:
        username = params.get("username") or params.get("user")
        if not username:
            return {"ok": False, "error": "username is required"}
        try:
            account = self.account_store.mark_terms_accepted(username)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "accepted_terms": account.profile.get("flags", {}).get("accepted_terms", False)}

    @staticmethod
    def _account_linked(params: Dict[str, Any]) -> Dict[str, Any]:
        # Always answer linked so players without an old RaceNet account can
        # reach the Clubs screen (routed locally via ALWAYS_LOCAL_METHODS in
        # httpd.py).  Body matches EGO's response for a linked account exactly.
        return {"ok": True, "IsLinked": True, "UpdatedTerms": False}

    def _clubs(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Return club challenges.

        Resolution order:
          1. If DR2_DEBUG_CLUBS_FILE env var is set, serve a synthetic clubs
             response built from that JSON file (one Challenge per probe
             entry).  This is used for the enum-mapping testing round to
             probe specific LocationId/TrackModelId/StageConditions tuples
             and read the game's resolved labels from the event-details UI.
          2. Otherwise, if api_client is configured, fetch from the DR3 server.
          3. Otherwise, return the hardcoded local-dev fallback.
        """
        import os
        debug_path = os.environ.get("DR2_DEBUG_CLUBS_FILE")
        if debug_path:
            try:
                return self._debug_clubs_from_file(debug_path)
            except Exception as exc:
                print(f"[CLUBS] DR2_DEBUG_CLUBS_FILE={debug_path} failed: {exc}")
                # Fall through to normal path

        if self.api_client is not None:
            result = self._clubs_from_api()
            if result is not None:
                return result
            # API is configured but returned nothing — return empty, not hardcoded data
            print("[CLUBS] API returned no clubs — returning empty")
            return {"ok": True, "Challenges": [], "Progress": [], "Clubs": []}

        return self._clubs_hardcoded_fallback()

    def _debug_clubs_from_file(self, path: str) -> Dict[str, Any]:
        """Build a synthetic clubs response from a JSON probe file.

        The JSON schema:
            {
              "probes": [
                {"name": "P01 L13 T626", "location_id": 13,
                 "track_model_id": 626, "stage_conditions": 1},
                ...
              ]
            }

        Each probe becomes its OWN club (with one challenge with one event
        with one stage) so the probes can be navigated via the clubs list's
        Left/Right arrows without hitting championship event-lock gates.
        The probe's `name` is used as the Club.Name so it can be identified
        from the Clubs list tile label.  Keep names ≤16 chars.
        """
        import json as _json
        with open(path, encoding="utf-8") as f:
            spec = _json.load(f)

        probes: List[Dict[str, Any]] = spec.get("probes", [])

        now = int(time.time())
        window = EntryWindow(
            visible=now - 172800, start=now - 86400,
            last_entry=now + 86400, end=now + 86400,
        )

        clubs_egonet: List[Dict[str, Any]] = []
        challenges_egonet: List[Dict[str, Any]] = []
        progress_egonet: List[Dict[str, Any]] = []

        for idx, probe in enumerate(probes):
            name = str(probe.get("name", f"P{idx:02d}"))[:20]
            loc_id = int(probe["location_id"])
            track_id = int(probe["track_model_id"])
            conditions = int(probe.get("stage_conditions", 1))

            club_int_id = _stable_int_id(f"debug-club-{idx}",
                                         base=100000, offset=idx)
            self._club_id_map[club_int_id] = f"debug-club-{idx}"

            chal_id = _stable_int_id(f"debug-probe-{idx}",
                                     base=700000, offset=idx)
            self._challenge_event_map[chal_id] = f"debug-{idx}"

            # Everything the location implies has to agree with the location,
            # or the game client crashes outright rather than erroring: the
            # discipline, and on a rallycross circuit the lapped-race stage
            # shape (see game_data.rallycross_stage_plan).
            try:
                is_rx = Location(loc_id).discipline == "rallycross"
            except (ValueError, AttributeError):
                is_rx = False
            discipline_id = 2 if is_rx else 1
            stage = Stage(
                stage_id=0,
                track_model_id=track_id,
                leaderboard_id=chal_id * 10,
                stage_conditions=conditions,
            )
            if is_rx:
                _apply_rallycross_stage_format(stage, *rallycross_stage_plan(1)[0])
            event = Event(
                event_id=chal_id,
                location_id=loc_id,
                discipline_id=discipline_id,
                # Club championship legs are never restartable (backlog 21):
                # upstream RaceNet's own club events carry NumberRestarts=0.
                number_restarts=0,
                stages=[stage],
                leaderboard_id=chal_id + 900000,
            )
            clubs_egonet.append(
                Club(
                    id=club_int_id,
                    name=name,
                    creator_name="discovery",
                    amount_of_events=1,
                ).to_egonet()
            )
            challenges_egonet.append(
                Challenge(
                    name=name,
                    challenge_id=chal_id,
                    club_id=club_int_id,
                    # Default to H2 FWD (vclass 100) if probe doesn't specify;
                    # empty requirements list appears to crash the game client.
                    requirements=[{"Type": 1, "Value": UInt32(int(probe.get("vehicle_class_id", 100)))}],
                    events=[event],
                    entry_window=window,
                    num_entrants=0,
                    leaderboard_id=chal_id + 800000,
                ).to_egonet()
            )

        print(f"[CLUBS] DEBUG MODE: serving {len(probes)} probes from {path}")
        return {
            "ok": True,
            "Challenges": challenges_egonet,
            "Progress": progress_egonet,
            "Clubs": clubs_egonet,
        }

    def _empty_clubs(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Deprecated alias kept for backwards compatibility."""
        return self._clubs(params)

    def _clubs_from_api(self) -> Optional[Dict[str, Any]]:
        """Fetch and convert clubs from the web API.  Returns None on failure."""
        assert self.api_client is not None
        try:
            data = self.api_client.get_clubs()
        except Exception as exc:
            print(f"[CLUBS] api_client.get_clubs() raised: {exc}")
            return None

        with self._state_lock:
            self._clubs_snapshot = data
            self._clubs_snapshot_ts = time.time()

        web_clubs = data.get("clubs", [])
        web_events = data.get("events", [])
        if self.verbose_logging:
            print(f"[STREAM] dispatcher: clubs_snapshot updated — "
                  f"{len(web_clubs)} clubs, {len(web_events)} events")

        if not web_clubs and not web_events:
            return None

        # Index events by their club_id for quick lookup
        events_by_club: Dict[str, list] = {}
        for evt in web_events:
            cid = evt.get("club_id") or "__global__"
            events_by_club.setdefault(cid, []).append(evt)

        clubs_egonet: List[Dict] = []
        challenges_egonet: List[Dict] = []
        # Multi-event championships build their own (correctly-keyed) Progress
        # entries; collect them here and exclude those events from the generic
        # per-event Progress builder so it can't emit a wrong-challenge entry.
        multi_progress: List[Dict[str, Any]] = []
        multi_event_ids: set = set()

        # Convert web clubs with their associated events.  Each web "event" is a
        # championship: one Challenge holding one or more game Events.
        for idx, wclub in enumerate(web_clubs):
            club_str_id: str = wclub.get("id", f"club-{idx}")
            club_name: str = wclub.get("name", f"Club {idx}")
            creator: str = wclub.get("created_by", "CommunityServer")

            # Derive a stable numeric ID from the string ID (no positional
            # offset — see _stable_int_id's contract on cached IDs).
            club_int_id = _stable_int_id(club_str_id, base=2000)
            self._club_id_map[club_int_id] = club_str_id

            club_events = events_by_club.get(club_str_id, [])
            if not club_events:
                continue  # skip clubs with no active events

            # A club whose single championship has >1 sub-event follows the
            # verified RaceNet multi-event model: serve one active event at a
            # time and advertise AmountOfEvents=N / EventIndex=current on the
            # Club (see notes/protocol_notes.md).  Every other club keeps the
            # original one-Challenge-per-championship behaviour untouched.
            if len(club_events) == 1:
                layout = [len(ev.get("stages", []) or [])
                          for ev in self._events_of(club_events[0])]
                if len(layout) > 1:
                    served = self._serve_multi_event_club(
                        club_events[0], club_str_id, club_int_id,
                        club_name, creator, layout,
                        description=wclub.get("description", "") or "",
                        member_count=len(wclub.get("members", []) or []),
                    )
                    if served is not None:
                        club_egonet, challenge_egonet, prog_entry = served
                        clubs_egonet.append(club_egonet)
                        challenges_egonet.append(challenge_egonet)
                        if prog_entry is not None:
                            multi_progress.append(prog_entry)
                        multi_event_ids.add(club_events[0].get("id", ""))
                    continue

            # Emit the Club entry ONCE per club (outside the event loop).
            # IsUpcoming: the web API only serves a club's upcoming events when
            # it has no live one, so a future start on any served event means
            # the whole club lists as upcoming (not already running).
            clubs_egonet.append(
                Club(
                    id=club_int_id,
                    name=club_name,
                    creator_name=creator,
                    amount_of_events=len(club_events),
                    is_upcoming=any(
                        self._event_starts_in_future(wevt)
                        for wevt in club_events
                    ),
                    description=wclub.get("description", "") or "",
                    member_count=len(wclub.get("members", []) or []),
                ).to_egonet()
            )

            for evt_idx, wevt in enumerate(club_events):
                chal_id = _stable_int_id(wevt.get("id", f"{club_str_id}-{evt_idx}"),
                                         base=200000)
                # Remember the mapping so StageComplete can reverse it
                self._challenge_event_map[chal_id] = wevt.get("id", "")

                car_class_label: str = wevt.get("car_class", "")
                vclass_id = self.api_client.resolve_vclass_id(car_class_label)
                # A club challenge must carry a confirmed vehicle-class
                # Requirement.  An unmappable class would otherwise produce an
                # empty/invalid Requirement, which crashes the game client, so
                # skip the championship rather than guess a fallback class.
                if vclass_id is None or vclass_id not in CONFIRMED_VEHICLE_CLASS_IDS:
                    print(f"[CLUBS] Unmappable car class '{car_class_label}' for "
                          f"event {wevt.get('id')} — skipping")
                    continue

                events_out = self._build_events_for_champ(wevt, chal_id)
                if not events_out:
                    print(f"[CLUBS] No resolvable events for {wevt.get('id')} — skipping")
                    continue

                num_entrants = self._entrants_for(wevt)
                vreqs = self._vehicle_requirements(wevt, vclass_id)
                challenges_egonet.append(
                    self._challenge_egonet(
                        wevt, chal_id, club_int_id,
                        vreqs if vreqs is not None
                        else [{"Type": 1, "Value": UInt32(vclass_id)}],
                        events_out, num_entrants, club_name,
                        use_inv_vehicle=self._use_inv_vehicle(wevt, vreqs),
                        # This path serves the whole championship as one
                        # challenge → union/omit across legs (equals the
                        # single leg's own pool when it has one).
                        leg=self._challenge_tyre_leg(wevt),
                    )
                )

        # Also include "global" events (no club_id) as standalone entries
        for evt_idx, wevt in enumerate(events_by_club.get("__global__", [])):
            chal_id = _stable_int_id(wevt.get("id", f"global-{evt_idx}"),
                                     base=300000)
            self._challenge_event_map[chal_id] = wevt.get("id", "")

            car_class_label = wevt.get("car_class", "")
            vclass_id = self.api_client.resolve_vclass_id(car_class_label)
            # Must carry a confirmed class Requirement — an unmappable class
            # crashes the game, so skip rather than guess a fallback.
            if vclass_id is None or vclass_id not in CONFIRMED_VEHICLE_CLASS_IDS:
                print(f"[CLUBS] Unmappable car class '{car_class_label}' for "
                      f"global event {wevt.get('id')} — skipping")
                continue

            events_out = self._build_events_for_champ(wevt, chal_id)
            if not events_out:
                continue

            # Use a synthetic club_id = 0 for global events
            global_club_id = 9000 + evt_idx
            clubs_egonet.append(
                Club(
                    id=global_club_id,
                    name=wevt.get("name", "Community Event"),
                    creator_name="CommunityServer",
                    amount_of_events=1,
                ).to_egonet()
            )
            vreqs = self._vehicle_requirements(wevt, vclass_id)
            challenges_egonet.append(
                self._challenge_egonet(
                    wevt, chal_id, global_club_id,
                    vreqs if vreqs is not None
                    else [{"Type": 1, "Value": UInt32(vclass_id)}],
                    events_out, 0, "Community Event",
                    use_inv_vehicle=self._use_inv_vehicle(wevt, vreqs),
                )
            )

        if not challenges_egonet:
            return None

        progress_egonet = multi_progress + self._build_user_progress(
            [e for e in web_events if e.get("id") not in multi_event_ids]
        )

        return {
            "ok": True,
            "Challenges": challenges_egonet,
            "Progress": progress_egonet,
            "Clubs": clubs_egonet,
        }

    # ── Championship → Challenge conversion helpers ────────────────────────

    @staticmethod
    def _epoch_utc(iso: str) -> int:
        """Naive-UTC ISO timestamp -> epoch seconds.

        Uses ``calendar.timegm`` (NOT ``datetime.timestamp()``, which would
        apply the host's local UTC offset) because the web app stores all
        times as naive UTC.
        """
        return calendar.timegm(datetime.fromisoformat(iso).timetuple())

    def _window_for(self, wevt: Dict[str, Any]) -> EntryWindow:
        """Build the Challenge EntryWindow from the championship start/end.

        Falls back to a now-relative window when the timestamps are missing or
        unparseable, matching the pre-scheduling behaviour.
        """
        try:
            start_ep = self._epoch_utc(wevt["start_time"])
            end_ep = self._epoch_utc(wevt["end_time"])
            if end_ep > start_ep:
                # Upcoming championship: the game lists a challenge once its
                # Visible time has passed but blocks entry until Start, so an
                # event shows as 'upcoming' from one day before it opens
                # (matches upstream RaceNet's Clubs_GetClubs.bin — a
                # future-dated challenge carries Visible = Start − 86400).
                visible = start_ep - 86400 if start_ep > int(time.time()) else start_ep
                return EntryWindow(
                    visible=visible, start=start_ep,
                    last_entry=end_ep, end=end_ep,
                )
        except (KeyError, ValueError, TypeError):
            pass
        now = int(time.time())
        return EntryWindow(
            visible=now - 172800, start=now - 86400,
            last_entry=now + 86400, end=now + 86400,
        )

    @staticmethod
    def _event_starts_in_future(wevt: Dict[str, Any]) -> bool:
        """True when the championship's start is still ahead (an unparseable or
        missing start is treated as live, matching ``_window_for``'s
        now-relative fallback).  Drives the Club entry's ``IsUpcoming`` flag —
        the game's clubs screen keys its started/upcoming state off it, so a
        scheduled championship must carry True or it lists as already running."""
        try:
            start_ep = RpcDispatcher._epoch_utc(wevt["start_time"])
        except (KeyError, ValueError, TypeError):
            return False
        return start_ep > int(time.time())

    @staticmethod
    def _stage_lb(chal_id: int, event_index: int, stage_index: int) -> int:
        """Unique stage LeaderboardId encoding (event_index, stage_index).

        For event_index 0 this reduces to the original ``chal_id*10 + stage``
        scheme, so single-event championships (every event today) keep their
        exact ids.  The results plumbing that reverses this for events past
        index 0 lands in a later stage.
        """
        return chal_id * 10 + event_index * 1_000_000 + stage_index

    def _events_of(self, wevt: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Return the championship's sub-events (v2 shape), or synthesize one
        from the legacy top-level fields so pre-v2 / debug-file events work."""
        events = wevt.get("events")
        if events:
            return events
        return [{
            "location": wevt.get("location", ""),
            "car_class": wevt.get("car_class", ""),
            "stages": wevt.get("stages", []),
        }]

    @staticmethod
    def _entrants_for(wevt: Dict[str, Any], leg_index: Optional[int] = None) -> int:
        """Challenge NumEntrants for a web championship dict.

        The web backend precomputes the counts into each ``/api/game/clubs``
        event dict — distinct current club members who completed at least one
        stage (``entrants_by_leg`` per leg, ``entrants_total`` over the whole
        championship) — because the dispatcher has no DB access.  ``leg_index``
        scopes to that leg (the per-leg serving model); ``None`` means the
        whole championship (single-challenge #39 model and the one-Challenge
        path)."""
        if leg_index is None:
            return int(wevt.get("entrants_total", 0) or 0)
        by_leg = wevt.get("entrants_by_leg") or []
        if 0 <= leg_index < len(by_leg):
            return int(by_leg[leg_index] or 0)
        return int(wevt.get("entrants_total", 0) or 0)

    def _leg_is_rx(self, wevt: Dict[str, Any], ev: Dict[str, Any]) -> bool:
        """True when a championship sub-event sits on a rallycross circuit."""
        assert self.api_client is not None
        loc_name = ev.get("location", "") or wevt.get("location", "")
        location_id = self.api_client.resolve_location_id(loc_name) if loc_name else None
        if location_id is None:
            return False
        try:
            return Location(location_id).discipline == "rallycross"
        except (ValueError, AttributeError):
            return False

    def _build_subevent(self, wevt: Dict[str, Any], chal_id: int, ei: int,
                        ev: Dict[str, Any]) -> Optional[Event]:
        """Build one game Event (a championship sub-event); None if the
        location/tracks can't be resolved.

        Resolves its own location + verified routes and builds stages from the
        stored per-stage route/conditions/surface-deg/service-area values (with
        backward-compatible fallbacks for legacy files).
        """
        assert self.api_client is not None  # only called with an api_client present
        loc_name = ev.get("location", "") or wevt.get("location", "")
        location_id = self.api_client.resolve_location_id(loc_name)
        if location_id is None:
            print(f"[CLUBS] Unknown location '{loc_name}' in event "
                  f"{wevt.get('id')} #{ei} — skipping sub-event")
            return None
        track_ids = self.api_client.tracks_for_location(location_id)
        if not track_ids:
            print(f"[CLUBS] No tracks for location {location_id} "
                  f"('{loc_name}') in event {wevt.get('id')} #{ei} — skipping")
            return None
        try:
            is_rx = Location(location_id).discipline == "rallycross"
        except (ValueError, AttributeError):
            is_rx = False
        stages = self._stages_for_subevent(ev, chal_id, ei, track_ids, is_rx=is_rx)
        # Rallycross is a lapped race: RaceNet's own RX events carry 5 restarts
        # and, on the multi-stage knockout format, a 20-car AI grid.  The
        # single-stage format is the solo daily (no grid).  Club championship
        # legs are never restartable (backlog 21) — upstream RaceNet's own club
        # events carry NumberRestarts=0, so we send 0 for every discipline.
        return Event(
            event_id=chal_id + ei * 10_000_000,
            location_id=location_id,
            discipline_id=2 if is_rx else 1,
            number_restarts=0,
            number_entrants=RX_GRID_ENTRANTS if (is_rx and len(stages) > 1) else 0,
            stages=stages,
            leaderboard_id=chal_id + 900000 + ei * 10_000_000,
        )

    def _build_events_for_champ(self, wevt: Dict[str, Any], chal_id: int) -> List[Event]:
        """Build the list of game Events for one championship (all sub-events)."""
        events_out: List[Event] = []
        for ei, ev in enumerate(self._events_of(wevt)):
            event = self._build_subevent(wevt, chal_id, ei, ev)
            if event is not None:
                events_out.append(event)
        return events_out

    @staticmethod
    def _active_event_index(layout: List[int], ep: Optional[Dict[str, Any]]) -> int:
        """Sub-event the player is currently on in a multi-event championship.

        Equals the number of fully-completed leading sub-events, capped at
        ``N-1`` so the last event stays 'active' once the championship is
        finished (matching RaceNet's ``EventIndex == AmountOfEvents-1`` at
        completion).

        The web backend stores completed stages in flat championship-ordinal
        slots (``_global_stage_index``) without a per-stage ``event_index``
        (see tests/test_championship_results.py), so progression is derived
        from the flat completed-stage count against the per-event stage layout.
        Stages complete in order within a championship, so a running count is
        sufficient.
        """
        completed_count = len((ep or {}).get("completed_stages", []))
        k = 0
        cumulative = 0
        for count in layout:
            cumulative += count
            if count > 0 and completed_count >= cumulative:
                k += 1
            else:
                break
        return min(k, max(len(layout) - 1, 0))

    @staticmethod
    def _leg_seconds(ev: Dict[str, Any]) -> int:
        """One sub-event's stored {days, hours, mins} duration in seconds."""
        d = ev.get("duration") or {}
        try:
            days = int(d.get("days", 0) or 0)
            hours = int(d.get("hours", 0) or 0)
            mins = int(d.get("mins", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return days * 86400 + hours * 3600 + mins * 60

    def _season_time_index(self, wevt: Dict[str, Any], events: List[Dict[str, Any]]) -> int:
        """Season mode: the active sub-event is set by wall-clock time.

        Leg i is active while now is inside
        ``[start + sum(durations[:i]), start + sum(durations[:i+1]))`` — i.e.
        each rally opens exactly when the previous one's window ends.  Before
        the championship starts, leg 0; after it ends, the last leg (matching
        multi-mode's 'last event stays active' behaviour).
        """
        try:
            start_ep = self._epoch_utc(wevt["start_time"])
        except (KeyError, ValueError, TypeError):
            return 0
        now = int(time.time())
        if now < start_ep:
            return 0
        offset = 0
        n = len(events)
        for i, ev in enumerate(events):
            dur = self._leg_seconds(ev)
            if dur <= 0:
                continue
            if now < start_ep + offset + dur:
                return i
            offset += dur
        return max(n - 1, 0)

    def _season_leg_window(
        self, wevt: Dict[str, Any], events: List[Dict[str, Any]], i: int,
    ) -> Optional[EntryWindow]:
        """EntryWindow of season leg i, staggered back-to-back from the
        championship start.  None when the timestamps or durations are missing
        (caller falls back to the whole-championship window)."""
        try:
            start_ep = self._epoch_utc(wevt["start_time"])
        except (KeyError, ValueError, TypeError):
            return None
        offset = sum(self._leg_seconds(ev) for ev in events[:i])
        dur = self._leg_seconds(events[i]) if 0 <= i < len(events) else 0
        leg_start = start_ep + offset
        leg_end = leg_start + dur
        if leg_end <= leg_start:
            return None
        # Upcoming leg: visible from leg_start − 86400 (see _window_for).
        visible = leg_start - 86400 if leg_start > int(time.time()) else leg_start
        return EntryWindow(
            visible=visible, start=leg_start,
            last_entry=leg_end, end=leg_end,
        )

    def _serve_multi_event_club(
        self, wevt: Dict[str, Any], club_str_id: str, club_int_id: int,
        club_name: str, creator: str, layout: List[int],
        description: str = "", member_count: int = 0,
    ) -> Optional[tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]]:
        """Serve a multi-event championship the RaceNet way: only the active
        sub-event, as its own single-event Challenge, with the Club advertising
        ``AmountOfEvents=N`` / ``EventIndex=current``.

        Returns ``(club_egonet, challenge_egonet, progress_egonet_or_None)`` or
        ``None`` if unresolvable.  The Progress entry (when the player has
        completed stages of the active event) is keyed to the ACTIVE challenge
        id and reflects THAT event's completion, so a finished event/championship
        shows as complete instead of enterable.  A distinct ChallengeID per
        sub-event makes the client re-fetch a fresh challenge when the
        championship advances (real RaceNet 946876->946877).  In Multi-Location
        Rally an unstarted leg is seeded with the previous leg's vehicle state
        so the player's car carries over between rallies.
        """
        assert self.api_client is not None
        num_events = len(layout)
        wevt_id = wevt.get("id", "")

        events = self._events_of(wevt)
        mode = wevt.get("mode") or "multi"
        ep = self._user_progress_for_event(wevt_id) if wevt_id else None
        if mode == "season":
            # Rally Season: the active rally is set by wall-clock time, not
            # progress — each leg opens exactly when its own window starts.
            active = self._season_time_index(wevt, events)
            entry_window = self._season_leg_window(wevt, events, active) \
                or self._window_for(wevt)
        else:
            # Multi-Location Rally: all rallies are available in one shared
            # window; progress decides which leg is active.
            active = self._active_event_index(layout, ep)
            entry_window = None  # whole-championship window
        # Club entry's IsUpcoming (the game's clubs screen keys its
        # started/upcoming state off this flag, not the challenge window):
        # True while the served window's start is still ahead.
        if entry_window is not None:
            is_upcoming = entry_window.start > int(time.time())
        else:
            is_upcoming = self._window_for(wevt).start > int(time.time())

        # The served challenge must require the ACTIVE leg's class: a Rally
        # Season may give each rally its own vehicle class (the top-level
        # field only carries the first leg's).  Multi-Location Rally legs all
        # share one class, so this is equivalent there.
        car_class_label: str = events[active].get("car_class") \
            or wevt.get("car_class", "")
        vclass_id = self.api_client.resolve_vclass_id(car_class_label)
        if vclass_id is None or vclass_id not in CONFIRMED_VEHICLE_CLASS_IDS:
            print(f"[CLUBS] Unmappable car class '{car_class_label}' for "
                  f"championship {wevt_id} leg {active} — skipping")
            return None

        base_chal_id = _stable_int_id(wevt_id or f"{club_str_id}-0",
                                      base=200000, offset=0)
        # #39 experiment (multi mode only): serve the WHOLE championship as one
        # challenge carrying every leg in Events[] (the upstream OFFICIAL
        # monthly-challenge shape), so the game can stay on the event screen
        # between legs.  The per-leg model below stays the default.
        single = self._single_challenge(wevt) and mode == "multi"
        if single:
            active_chal_id = base_chal_id
            with self._state_lock:
                self._challenge_event_map[active_chal_id] = wevt_id
                self._multi_event_challenges.add(active_chal_id)
        else:
            active_chal_id = base_chal_id + active
            with self._state_lock:
                self._challenge_event_map[active_chal_id] = wevt_id
                self._challenge_subevent_map[active_chal_id] = active

        if single:
            events_out = self._build_events_for_champ(wevt, base_chal_id)
            if not events_out:
                print(f"[CLUBS] No resolvable events for {wevt_id} — skipping")
                return None
        else:
            event = self._build_subevent(wevt, base_chal_id, active, events[active])
            if event is None:
                print(f"[CLUBS] Active event {active} of {wevt_id} unresolvable — skipping")
                return None
            events_out = [event]

        num_entrants = self._entrants_for(wevt, None if single else active)
        club_egonet = Club(
            id=club_int_id, name=club_name, creator_name=creator,
            amount_of_events=num_events, event_index=active,
            is_upcoming=is_upcoming,
            description=description, member_count=member_count,
        ).to_egonet()
        # vehicle_ids is a championship-level setting; when set it replaces the
        # active leg's class requirement for every leg of this championship.
        vreqs = self._vehicle_requirements(wevt, vclass_id)
        challenge_egonet = self._challenge_egonet(
            wevt, active_chal_id, club_int_id,
            vreqs if vreqs is not None
            else [{"Type": 1, "Value": UInt32(vclass_id)}],
            events_out, num_entrants, club_name,
            entry_window=entry_window,
            use_inv_vehicle=self._use_inv_vehicle(wevt, vreqs),
            # Per-leg model (default): the served challenge IS the active leg,
            # so the challenge-level tyre keys carry that leg's own values.
            # The #39 single-challenge experiment carries every leg in one
            # challenge → union/omit (compounds) + identical-only
            # (defaults) rule.
            leg=self._challenge_tyre_leg(wevt) if single else events[active],
        )
        prev_was_rx = (
            self._leg_is_rx(wevt, events[active - 1])
            if mode == "multi" and active > 0 else False
        )
        progress_egonet = self._multi_event_progress(
            active_chal_id, layout, active, ep,
            carry_over=(mode == "multi"),
            prev_was_rx=prev_was_rx,
            championship_time=(mode == "multi"),
            # Per-leg model: the game always sends EventIndex=0 (the served
            # challenge IS one leg).  Single-challenge model: the entry must
            # point at the active leg inside the shared Events[] list.
            event_index=active if single else 0,
        )
        return club_egonet, challenge_egonet, progress_egonet

    @staticmethod
    def _vehicle_is_rx(vehicle_id: int) -> bool:
        """True when the vehicle belongs to a rallycross class."""
        try:
            return Vehicle(vehicle_id).vehicle_class in _RX_VEHICLE_CLASSES
        except (ValueError, KeyError):
            return False

    @staticmethod
    def _carry_vehicle(
        completed: List[Dict[str, Any]],
    ) -> tuple[int, int]:
        """Vehicle/livery to carry over from the player's completed stages.

        Prefers the last entry, but a DNF close-out entry can be sparse (no
        vehicle data of its own), so walk back to the nearest stage that has
        a real livery; the default-livery table covers vehicles with no
        captured livery at all.  A zero livery must never be served — the
        game dereferences it when preparing the next stage (crash).
        """
        if not completed:
            return 0, 0
        src = completed[-1]
        for e in reversed(completed):
            if e.get("livery_id"):
                src = e
                break
        vehicle_id = src.get("vehicle_id") or 0
        if not isinstance(vehicle_id, int):
            vehicle_id = 0
        livery_id = src.get("livery_id", 0) or _LIVERY_FOR_VEHICLE.get(
            vehicle_id, 0)
        return vehicle_id, livery_id

    @staticmethod
    def _last_state_entry(
        completed: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Most recent stage entry that actually carries a tuning blob.

        DNF close-out entries are sparse (time/race_status/vehicle only — the
        StageComplete payload has no TuningSetup), so after a terminal damage
        ``completed[-1]`` holds no setup and reading vehicle state from it
        serves the neutral default blob: the driver's tune is lost at the next
        service area.  Walk back to the nearest stage whose begin captured the
        real setup (same pattern as _carry_vehicle)."""
        for e in reversed(completed):
            if e.get("tuning_setup_b64"):
                return e
        return completed[-1] if completed else {}

    @staticmethod
    def _done_in_range(completed_stages: List[Dict[str, Any]],
                       offset: int, count: int) -> int:
        """Number of completed stages whose flat slot falls in
        ``[offset, offset + count)`` — the within-leg progress of a
        multi-event championship.  Unlike a prefix count (``len - offset``),
        this is correct for Rally Season players who joined mid-season: their
        first played leg IS the active one, so their slots start at
        ``offset``, not 0 (a prefix count read 0 and never showed the leg as
        complete)."""
        n = 0
        for s in completed_stages:
            v = s.get("stage_index")
            try:
                idx = int(v) if v is not None else -1
            except (TypeError, ValueError):
                idx = -1
            if offset <= idx < offset + count:
                n += 1
        return n

    def _multi_event_progress(
        self, challenge_id: int, layout: List[int], active: int,
        ep: Optional[Dict[str, Any]], carry_over: bool = False,
        prev_was_rx: bool = False,
        championship_time: bool = False,
        event_index: int = 0,
    ) -> Optional[Dict[str, Any]]:
        """Progress entry for the active event of a multi-event championship,
        keyed to the currently-served challenge id.

        Returns None when the player hasn't completed any of THIS event's stages
        (so the game shows it enterable).  When the event's stages are all done
        the entry is ``State=2`` (finished) — which is how a completed event /
        championship is shown as complete rather than re-enterable.

        With ``carry_over`` (Multi-Location Rally), a leg the player hasn't
        started yet still gets a ``State=1`` entry seeded with the previous
        leg's final vehicle state (car, livery, damage, tyres, tuning): the
        game resumes into that car instead of showing the car-select screen
        again.  Rally Season legs are independent and never carry over.

        Tyres are an exception: values reported by an RX stage (compound >=
        13) are invalid on rally cars and crash the game when restored — in
        the Tires button after an RX leg, or on stage load when resuming a
        mid-leg RX stage in a rally car.  In both cases the seed falls back
        to the same defaults upstream RaceNet seeds multi-rally entries with
        (TyreCompound 7 / TyresRemaining 2); the game converts to its own RX
        representation itself when an RX stage loads.

        With ``championship_time`` (Multi-Location Rally), ChampTimeMs is the
        running championship total instead of this leg's own stages (backlog
        38) — consistent with the StageBegin/StageComplete responses.
        """
        completed = (ep or {}).get("completed_stages", [])
        completed_count = len(completed)
        offset = sum(layout[:active])
        event_stage_count = layout[active] if 0 <= active < len(layout) else 0
        # Within-event progress counts the completed stages in this event's
        # flat range (see _done_in_range).  A prefix count breaks for Rally
        # Season mid-season joiners, whose slots start at `offset`, not 0.
        done_in_event = self._done_in_range(
            completed, offset, event_stage_count)
        if done_in_event <= 0:
            if not carry_over or completed_count <= 0:
                return None  # not started -> enterable, no Progress entry
            last = completed[completed_count - 1]
            state_entry = self._last_state_entry(completed)
            vehicle_id, livery_id = self._carry_vehicle(completed)
            if prev_was_rx:
                # RX stage tyre values are invalid on rally tracks — seed the
                # upstream defaults instead (see docstring).
                tyre_compound, tyres_remaining = 7, 2
            else:
                tyre_compound = int(state_entry.get("tyre_compound", 0) or 7)
                tyres_remaining = int(state_entry.get("tyres_remaining", 0) or 2)
            return self._build_progress_dict(
                challenge_id=challenge_id,
                target_stage_index=0,
                state=1,
                vehicle_id=vehicle_id,
                livery_id=livery_id,
                meters_driven=0,
                champ_time_ms=(self._time_in_range(completed, 0, None)
                               if championship_time else 0),
                has_repaired=bool(last.get("has_repaired", False)),
                repair_penalty_ms=int(last.get("repair_penalty_ms", 0) or 0),
                vehicle_damage=self._damage_from_dict(last.get("vehicle_damage")),
                tyre_compound=tyre_compound,
                tyres_remaining=tyres_remaining,
                tuning_bytes=self._decode_tuning_b64(
                    state_entry.get("tuning_setup_b64", "") or ""),
                attempts_left=self._attempts_left_for(ep),
                event_index=event_index,
            )

        all_done = done_in_event >= event_stage_count
        state = 2 if all_done else 1
        target_stage_index = (event_stage_count - 1) if all_done else done_in_event

        last = completed[completed_count - 1] if completed else {}
        state_entry = self._last_state_entry(completed)
        vehicle_id, livery_id = self._carry_vehicle(completed)
        tyre_compound = int(state_entry.get("tyre_compound", 0) or 7)
        tyres_remaining = int(state_entry.get("tyres_remaining", 0) or 2)
        if (tyre_compound >= _RX_TYRE_COMPOUND_MIN
                and not self._vehicle_is_rx(vehicle_id)):
            # Mid-leg resume of an RX stage in a rally car: the persisted
            # state carries the game's internal RX tyre values, which crash
            # the client on load.  Seed the upstream defaults instead — the
            # game converts to its own RX representation when the stage loads.
            tyre_compound, tyres_remaining = 7, 2
        return self._build_progress_dict(
            challenge_id=challenge_id,
            target_stage_index=target_stage_index,
            state=state,
            vehicle_id=vehicle_id,
            livery_id=livery_id,
            meters_driven=last.get("meters_driven", 0) or 0,
            champ_time_ms=(self._time_in_range(completed, 0, None)
                           if championship_time
                           else self._time_in_range(
                               completed, offset, event_stage_count)),
            has_repaired=bool(last.get("has_repaired", False)),
            repair_penalty_ms=int(last.get("repair_penalty_ms", 0) or 0),
            vehicle_damage=self._damage_from_dict(last.get("vehicle_damage")),
            tyre_compound=tyre_compound,
            tyres_remaining=tyres_remaining,
            tuning_bytes=self._decode_tuning_b64(
                state_entry.get("tuning_setup_b64", "") or ""),
            attempts_left=self._attempts_left_for(ep, completed=(state == 2)),
            event_index=event_index,
        )

    @staticmethod
    def _default_conditions_for_track(track_id: int) -> Optional[int]:
        """First conditions option of the location this track belongs to.

        Used only when a stage carries no id at all: there is no globally safe
        value to fall back on (Varmland offers snow only, so not even 1).
        """
        try:
            location = Track(track_id).location
        except ValueError:
            return None
        return default_stage_conditions_for_location(location)

    def _stages_for_subevent(self, ev: Dict[str, Any], chal_id: int,
                             ei: int, track_ids: List[int],
                             is_rx: bool = False) -> List[Stage]:
        track_set = set(track_ids)
        web_stages = ev.get("stages") or [None]
        stages: List[Stage] = []
        # Per-event RX lap option (club championships): when the stored event
        # leg carries rx_laps every stage runs that many laps; otherwise the
        # RaceNet per-stage-type defaults apply.  Laps must stay >= 1 — 0 is
        # the rally shape and crashes the game on an RX circuit.
        rx_laps: Optional[int] = None
        raw_laps = ev.get("rx_laps")
        if raw_laps is not None:
            try:
                rx_laps = max(1, int(raw_laps))
            except (TypeError, ValueError):
                rx_laps = None
        rx_plan = rallycross_stage_plan(len(web_stages), laps=rx_laps) if is_rx else []
        for si, ws in enumerate(web_stages):
            ws = ws or {}
            # Route: use the stored verified track_id; fall back to positional.
            tid = ws.get("track_id")
            try:
                tid = int(tid) if tid is not None else None
            except (TypeError, ValueError):
                tid = None
            track_id = tid if (tid is not None and tid in track_set) \
                else track_ids[si % len(track_ids)]
            # Conditions: served as stored.  Validity is a per-location
            # property (see STAGE_CONDITIONS_BY_LOCATION) enforced where events
            # are written — the create forms and the generator — and repaired
            # in stored data by web/migrations, so nothing is converted here.
            #
            # A stage with NO id at all still needs one, and the Stage default
            # is 1, which Varmland cannot load.  Take the default from the
            # location this stage will actually load instead; only data written
            # by something other than this server can reach it.
            cid = ws.get("conditions_id")
            try:
                cid = int(cid) if cid is not None else None
            except (TypeError, ValueError):
                cid = None
            if cid is None:
                cid = self._default_conditions_for_track(track_id)
            stage_conditions = cid if cid is not None else Stage().stage_conditions
            # Surface degradation (best-guess mapping; default = engine value).
            surface_degrad = (
                surface_degrad_for_level(ws["surface_deg"])
                if ws.get("surface_deg") is not None else 0.25
            )
            # Service area (best-guess mapping; legacy fallback = alternate parity).
            if ws.get("service_area") is not None:
                has_service_area, svc_settings_id = service_area_for_level(ws["service_area"])
            else:
                has_service_area, svc_settings_id = (si % 2 == 0), 2
            stage = Stage(
                stage_id=si,
                track_model_id=track_id,
                has_service_area=has_service_area,
                svc_settings_id=svc_settings_id,
                surface_degrad=surface_degrad,
                leaderboard_id=self._stage_lb(chal_id, ei, si),
                stage_conditions=stage_conditions,
                # LO tyre pool: the service before this stage adds a set to
                # the event's shared pool.  Stored per stage by the builder;
                # legacy legs without the key keep the old behaviour (True).
                new_tyres=bool(ws.get("new_tyres", True)),
            )
            if is_rx:
                # A rallycross stage is a lapped race; the stored service-area
                # and surface-degradation levels are rally concepts, so the
                # values RaceNet always used for RX replace them.  RX always
                # services, so it always adds a tyre set to the pool.
                _apply_rallycross_stage_format(stage, *rx_plan[si])
                stage.new_tyres = True
            elif not has_service_area:
                # Builder interlock (enforced at parse time too): a stage
                # without a service area can never hand out a new tyre set.
                stage.new_tyres = False
            stages.append(stage)
        if not stages:
            stage = Stage(
                stage_id=0, track_model_id=track_ids[0],
                has_service_area=True,
                leaderboard_id=self._stage_lb(chal_id, ei, 0),
            )
            if is_rx:
                _apply_rallycross_stage_format(stage, *rallycross_stage_plan(1)[0])
            stages.append(stage)
        return stages

    def _vehicle_requirements(self, wevt: Dict[str, Any], vclass_id: int) -> Optional[List[Dict[str, Any]]]:
        """Optional per-vehicle restriction (backlog #13 probe).

        ``settings.vehicle_ids`` — a list of confirmed VehicleIds — restricts
        the challenge to those vehicles.  The requirement list is served in
        Filipe411's class-first shape (2026-12-12, LOCAL ONLY/MOD/singleCarClub.md):
        the vehicle-class entry LEADS, followed by one Type=0 entry per allowed
        vehicle (``[{Type 1, Value: class}, {Type 0, Value: vid}, ...]``).
        The club car-list builder reads Requirements[0].Value as a
        vehicle_class row WITHOUT checking its Type — every cars-first shape we
        tried put a car id first and crashed the client (dirtrally2.exe +
        0xF3FB0); official single-car dailies never reach that list because
        StateChallengeStart reads each requirement by Type.  Returns None when
        unset, when any entry is not a confirmed id (invalid ids crash the
        game client, so callers fall back to the class requirement), or when
        the requesting DLL predates car-list filtering (0.7.48) — Type=0
        entries would reach the game's car screen and crash it.
        """
        settings = wevt.get("settings") or {}
        vids = settings.get("vehicle_ids")
        if not isinstance(vids, list) or not vids:
            return None
        if not self._supports_vehicle_restrictions():
            return None
        t0: List[Dict[str, Any]] = []
        for v in vids:
            try:
                vid = int(v)
            except (TypeError, ValueError):
                return None
            if vid not in VEHICLES:
                return None
            t0.append({"Type": 0, "Value": UInt32(vid)})
        return [{"Type": 1, "Value": UInt32(vclass_id)}] + t0

    def _use_inv_vehicle(self, wevt: Dict[str, Any],
                         vreqs: Optional[List[Dict[str, Any]]]) -> bool:
        """UseInvVehicle flag for a served challenge.

        Defaults to True only when per-vehicle (Type=0) requirements are
        active, mirroring upstream EGO single-car challenges. An explicit
        boolean ``settings.use_inv_vehicle`` on the event overrides the
        default — used by the #13 in-game isolation test (T0 requirements
        with UseInvVehicle=false, the shape real EGO club challenges carry).
        """
        settings = wevt.get("settings") or {}
        flag = settings.get("use_inv_vehicle")
        if isinstance(flag, bool):
            return flag
        return vreqs is not None

    @staticmethod
    def _single_challenge(wevt: Dict[str, Any]) -> bool:
        """#39 experiment gate.

        ``settings.single_challenge`` (boolean) makes the club path serve the
        WHOLE championship as one challenge carrying every leg in ``Events[]``
        (the upstream OFFICIAL monthly-challenge shape) instead of the verified
        per-leg model (one single-event challenge per active leg).  Off by
        default, so existing clubs keep the per-leg serving untouched.
        """
        settings = wevt.get("settings") or {}
        return bool(settings.get("single_challenge", False))

    def _per_subevent(self, challenge_id: int) -> bool:
        """True when the served challenge covers ONE sub-event at a time.

        Both serving models address stages as (EventIndex, local StageIndex):
        per-leg ids (challenge id = base + active, in ``_challenge_subevent_map``)
        and #39 single-challenge ids (in ``_multi_event_challenges``, where the
        game sends EventIndex = leg index).  Legacy single-event challenges are
        absent from both maps.
        """
        return (challenge_id in self._challenge_subevent_map
                or challenge_id in self._multi_event_challenges)

    def _effective_lo_version(self) -> Optional[tuple]:
        """Best available version signal for the requesting LO client.

        The DLL version from the URL path is authoritative: the DLL assembles
        the URL and stamps its own version there, while released builds send
        the game's own ``Codemasters-Egonet`` User-Agent (the LO suffix on
        the EgoNet routes only starts with DLL 0.7.49).  When the path
        segment is unparseable, fall back to the User-Agent suffix.
        None = no usable signal → treat as "unknown version" (NOT capable).
        """
        if self._current_dll_version is not None:
            return self._current_dll_version
        return self._current_lo_version

    def _supports_tyre_rules(self) -> bool:
        """True when the requesting LO client understands the club tyre rules.

        The first build that strips the keys is DLL 0.7.44 (== public
        release v0.95).  A client with no usable version signal (or an older
        one) does NOT strip them — leaving them in the challenge dict would
        let them reach the game's parser and crash it — so the keys are
        served only to versions that consume them.  Two-part public form
        compares against (0, 95); three-part build form against (0, 7, 44).
        """
        v = self._effective_lo_version()
        if v is None:
            return False
        if len(v) == 2:
            return v >= (0, 95)
        if len(v) == 3:
            return v >= (0, 7, 44)
        return False

    def _supports_vehicle_restrictions(self) -> bool:
        """True when the requesting DLL filters per-vehicle (Type=0) car lists.

        Car-list filtering is a DLL feature from 0.7.48 (the class entry plus
        the Type=0 cars, the DLL hides all but the listed cars in the car
        screen).  Older DLLs pass the Requirement array through to the game,
        whose car screen crashes on a Type=0 entry — so the cars are served
        only to DLLs that filter them.  Only the three-part DLL form counts:
        there is no agreed mod-version equivalent of 0.7.48.
        """
        v = self._effective_lo_version()
        return v is not None and len(v) == 3 and v >= (0, 7, 48)

    @staticmethod
    def _leg_tyre_pool(wevt: Dict[str, Any],
                       leg: Optional[Dict[str, Any]]) -> Any:
        """Effective allowed-compound pool for one served leg (2026-12-31).

        A leg that carries its own ``tyre_compounds`` key (per-event picker)
        wins — an explicit ``[]`` means "no restriction" and must NOT fall
        back to the championship settings, or an owner deliberately clearing
        one rally's pool would silently re-apply the old pool.  A leg
        WITHOUT the key (championship stored before the per-event picker)
        falls back to ``settings.tyre_compounds``, where those events keep
        their pool.  ``leg=None`` always uses the settings.
        """
        if leg is not None and "tyre_compounds" in leg:
            return list(leg.get("tyre_compounds") or [])
        return (wevt.get("settings") or {}).get("tyre_compounds")

    @staticmethod
    def _leg_tyre_default(wevt: Dict[str, Any],
                          leg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Effective default dry/wet tyres for one served leg (2026-12-31).

        Same model as :meth:`_leg_tyre_pool`: a leg carrying its own
        ``tyre_default`` key (per-event picker) wins — an explicit ``{}``
        means "game defaults" and must NOT fall back to the championship
        settings.  A leg WITHOUT the key (stored before the per-event
        picker) falls back to ``settings.tyre_default``.  ``leg=None`` always
        uses the settings.  Returns a plain dict (possibly empty).
        """
        if leg is not None and "tyre_default" in leg:
            d = leg.get("tyre_default")
            return dict(d) if isinstance(d, dict) else {}
        d = (wevt.get("settings") or {}).get("tyre_default")
        return dict(d) if isinstance(d, dict) else {}

    @staticmethod
    def _all_legs_tyre_default(wevt: Dict[str, Any]) -> Dict[str, Any]:
        """Default dry/wet tyres for a challenge carrying EVERY leg.

        Analogue of the compound union/omit rule: each leg is resolved to
        its effective default via :meth:`_leg_tyre_default` (per-leg key
        wins, legacy legs take the settings).  The single challenge-level
        key can only be emitted when EVERY leg resolves to the SAME
        defaults — otherwise a value fitted for one leg would wrongly apply
        to another, so ``{}`` (game defaults) is the safe direction.  All
        legacy legs share the settings value, so legacy events keep their
        exact previous behaviour.
        """
        events = wevt.get("events") or [{
            "location": wevt.get("location", ""),
            "car_class": wevt.get("car_class", ""),
            "stages": wevt.get("stages", []),
        }]
        effs = [
            {k: v for k, v in RpcDispatcher._leg_tyre_default(wevt, ev).items()
             if k in ("dry", "wet") and v is not None}
            for ev in events
        ]
        if effs and all(e == effs[0] for e in effs):
            return effs[0]
        return {}

    def _challenge_tyre_leg(self, wevt: Dict[str, Any],
                            leg: Optional[Dict[str, Any]] = None
                            ) -> Optional[Dict[str, Any]]:
        """Resolve the ``leg`` argument for :meth:`_challenge_egonet`.

        ``leg`` set → the single leg the served challenge carries (per-leg
        pool and per-leg defaults; settings fallback for legacy legs).
        ``leg`` None → the challenge carries EVERY leg of the championship in
        ``Events[]`` (the legacy one-challenge shape), where the single
        challenge-level ``tyre_compounds`` key can only safely be the UNION
        of the per-leg pools when ALL legs restrict the pool; if any leg is
        unrestricted the key is omitted (empty pool = the game's default
        tyres per location).  The union may be over-permissive between legs
        but never wrongly restrictive.  ``tyre_default`` follows the
        identical-only rule (:meth:`_all_legs_tyre_default`).  The returned
        synthetic dict ALWAYS carries both keys so the per-leg resolvers
        treat it as a resolved leg, never as the settings.
        """
        if leg is not None:
            return leg
        pools = [self._leg_tyre_pool(wevt, ev) for ev in self._events_of(wevt)]
        restricted = [p for p in pools if isinstance(p, list) and p]
        resolved: Dict[str, Any] = {}
        if pools and len(restricted) == len(pools):
            union = sorted({int(c) for p in restricted
                            for c in p if str(c).strip().isdigit()})
            if union:
                resolved["tyre_compounds"] = union
        else:
            resolved["tyre_compounds"] = []  # explicit empty pool = omit
        resolved["tyre_default"] = self._all_legs_tyre_default(wevt)
        return resolved

    def _challenge_egonet(self, wevt: Dict[str, Any], chal_id: int, club_int_id: int,
                          requirements: List[Dict[str, Any]], events_out: List[Event],
                          num_entrants: int, default_name: str,
                          entry_window: Optional[EntryWindow] = None,
                          use_inv_vehicle: bool = False,
                          leg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        settings = wevt.get("settings") or {}

        def _ov(key: str, default: int) -> int:
            v = settings.get(key)
            return int(v) if isinstance(v, int) else default
        chal = Challenge(
            name=wevt.get("name", default_name),
            challenge_type=_ov("challenge_type", 2),
            scoring_type=_ov("scoring_type", 2),
            challenge_id=chal_id,
            club_id=club_int_id,
            requirements=requirements,
            events=events_out,
            entry_window=entry_window if entry_window is not None else self._window_for(wevt),
            num_entrants=num_entrants,
            leaderboard_id=chal_id + 800000,
            is_hardcore=bool(settings.get("hardcore_damage", True)),
            exterior_cams=not bool(settings.get("force_cockpit_camera", False)),
            allow_assists=bool(settings.get("allow_assists", True)),
            unxpectd_moments=bool(settings.get("unexpected_moments", True)),
            mode=_ov("challenge_mode", 1),
            use_inv_vehicle=use_inv_vehicle,
        ).to_egonet()
        # Allowed physics models for this event (LO): the DLL reads the array
        # from the challenge and enforces it in-game; all three present = all
        # allowed. Absent key = no restriction (vanilla clients ignore it).
        physics = settings.get("physics")
        if isinstance(physics, list) and physics:
            chal["physics"] = [str(p) for p in physics]
        # LO tyre rules (dr3_club_tyre_setup_rules_2026-12-28): same contract
        # as physics — lowercase keys the DLL reads and removes before the
        # game parses the challenge.  Absent key = game default / allowed.
        #
        # Per-leg pools AND default dry/wet tyres (2026-12-31): both tyre
        # picks are stored per rally (leg).  The per-leg serving model serves
        # one leg as its own single-Event challenge, so the challenge-level
        # keys naturally carry that leg's own values (``leg``).  A challenge
        # carrying EVERY leg resolves via the union/omit (compounds) and
        # identical-only (defaults) rules in ``_challenge_tyre_leg``.  The
        # stored per-leg values ride along in ``legs_json`` for the record;
        # the wire contract stays challenge-level (spec: filipe reply
        # 2026-12-31).
        #
        # Version gate: only clients that STRIP these keys (DLL 0.7.44 /
        # v0.95 and newer) may receive them.  An older client leaves them in
        # the dict and the game's parser chokes, so for unsupported versions
        # we suppress the challenge-level keys AND pop the per-stage
        # new_tyres flag (models.Stage.to_egonet always emits it) out of the
        # already-serialized stages.  Unknown/absent version = unsupported.
        if self._supports_tyre_rules():
            def _compound(v) -> int:
                try:
                    cid = int(v)
                except (TypeError, ValueError):
                    return 0
                return cid if 1 <= cid <= 13 else 0

            compounds = self._leg_tyre_pool(wevt, leg)
            if isinstance(compounds, list):
                allowed = [cid for c in compounds if (cid := _compound(c))]
                if allowed:
                    chal["tyre_compounds"] = allowed
            tyre_default = self._leg_tyre_default(wevt, leg)
            if isinstance(tyre_default, dict):
                fitted = {k: _compound(v) for k, v in tyre_default.items() if k in ("dry", "wet")}
                fitted = {k: cid for k, cid in fitted.items() if cid}
                if fitted:
                    chal["tyre_default"] = fitted
            if settings.get("tuning") is False:
                chal["tuning"] = False
        else:
            for ev in chal.get("Events") or []:
                for st in ev.get("Stages") or []:
                    if isinstance(st, dict):
                        st.pop("new_tyres", None)
        return chal

    # VehicleDamage field order MUST match upstream exactly — the game
    # parses this as an ordered struct. Used by Progress builders below.
    @staticmethod
    def _damage_from_dict(d: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        d = d or {}
        return {
            "WheelsWear":   UInt32(int(d.get("wheels_wear", 0))),
            "Turbo":        UInt32(int(d.get("turbo", 0))),
            "Springs":      UInt32(int(d.get("springs", 0))),
            "Radiator":     float(d.get("radiator", 0.0)),
            "Lights":       float(d.get("lights", 0.0)),
            "Gearbox":      UInt32(int(d.get("gearbox", 0))),
            "WheelsImpact": UInt32(int(d.get("wheels_impact", 0))),
            "Exhaust":      float(d.get("exhaust", 0.0)),
            "DiffImpact":   UInt32(int(d.get("diff_impact", 0))),
            "DiffWear":     UInt32(int(d.get("diff_wear", 0))),
            "Dampers":      UInt32(int(d.get("dampers", 0))),
            "Clutch":       float(d.get("clutch", 0.0)),
            "Brakes":       UInt32(int(d.get("brakes", 0))),
            "Bodywork":     UInt32(int(d.get("bodywork", 0))),
            "Engine":       float(d.get("engine", 0.0)),
            "QuickRepairs": UInt16(int(d.get("quick_repairs", 0))),
        }

    # VehicleMud field order MUST match upstream exactly — only included in
    # StageComplete responses (not StageBegin, not Clubs.GetClubs).
    @staticmethod
    def _mud_from_dict(d: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        d = d or {}
        return {
            "Dirt":        float(d.get("dirt", 0.0)),
            "WheelMud0":   float(d.get("wheel_mud_0", d.get("wheel_mud0", 0.0))),
            "WheelMud1":   float(d.get("wheel_mud_1", d.get("wheel_mud1", 0.0))),
            "WheelMud2":   float(d.get("wheel_mud_2", d.get("wheel_mud2", 0.0))),
            "WheelMud3":   float(d.get("wheel_mud_3", d.get("wheel_mud3", 0.0))),
            "Mud":         float(d.get("mud", 0.0)),
            "CleanHeight": float(d.get("clean_height", 0.0)),
            "CleanDirt":   float(d.get("clean_dirt", 0.0)),
            "CleanMud":    float(d.get("clean_mud", 0.0)),
        }

    @staticmethod
    def _build_progress_dict(
        challenge_id: int,
        target_stage_index: int,
        state: int,
        vehicle_id: int,
        livery_id: int,
        meters_driven: int,
        champ_time_ms: int,
        has_repaired: bool,
        repair_penalty_ms: int,
        vehicle_damage: Dict[str, Any],
        tyre_compound: int,
        tyres_remaining: int,
        tuning_bytes: bytes,
        attempts_left: int,
        percentile: int = 0,
        vehicle_mud: Optional[Dict[str, Any]] = None,
        event_index: int = 0,
    ) -> Dict[str, Any]:
        """Build a single Progress dict matching upstream's wire shape exactly.

        Field order, names, and EgoNet types are all verified against captured
        upstream RaceNetChallenges.StageBegin/StageComplete responses (1606-byte
        and 822-byte bodies decoded on 2026-04-27 from 159.153.126.42).

        ``vehicle_mud`` is only populated for StageComplete-style responses;
        StageBegin and Clubs.GetClubs Progress entries omit it.

        ``event_index`` is 0 for every per-leg / single-event challenge (the
        served challenge covers one leg); a #39 single-challenge entry points
        at the active leg inside the shared Events[] list.
        """
        progress: Dict[str, Any] = {
            "ChallengeID":   challenge_id,
            "EventIndex":    event_index,
            "StageIndex":    target_stage_index,
            "State":         state,
            "StageTimeMs":   UInt32(0),
            "VehicleInstId": Int64(0),
            "VehicleId":     UInt32(vehicle_id),
            "LiveryId":      UInt32(livery_id),
            "MetersDriven":  meters_driven,
            "Percentile":    percentile,
            "ChampTimeMs":   UInt32(champ_time_ms),
            "HasRepaired":   has_repaired,
            "RepairPenalty": UInt32(repair_penalty_ms),
            "VehicleDamage": vehicle_damage,
        }
        if vehicle_mud is not None:
            progress["VehicleMud"] = vehicle_mud
        progress["TyreCompound"]   = UInt32(tyre_compound)
        progress["TyresRemaining"] = UInt32(tyres_remaining)
        progress["TuningSetup"]    = tuning_bytes
        progress["AttemptsLeft"]   = attempts_left
        return progress

    @staticmethod
    def _zero_reward() -> Dict[str, Any]:
        """Build a fully-zeroed EventReward/ChampReward matching upstream's shape.

        Field order and EgoNet types verified against the StageComplete capture.
        ``Reason.Source`` mirrors the observed upstream wire value (4) — see
        :class:`game_data.RewardSource.UNKNOWN_4`.
        """
        from .game_data import RewardSource
        return {
            "Id": Int64(0),
            "Reason": {
                "Source":         int(RewardSource.UNKNOWN_4),
                "Type":           0,
                "FinishPosition": 0,
                "FinishTimeMs":   0,
                "SourceEntityId": Int64(0),
                "SourceName":     "",
            },
            "Message":         "",
            "SoftCurrency":    0,
            "GarageSlots":     0,
            "Items":           [],
            "IsGlobalBoosted": False,
        }

    def _get_my_progress_safe(self) -> Optional[Dict[str, Any]]:
        """Fetch get_my_progress(), suppressing/logging any error."""
        if self.api_client is None:
            return None
        try:
            return self.api_client.get_my_progress()
        except Exception as exc:
            print(f"[PROGRESS] get_my_progress() failed: {exc}")
            return None

    def _user_progress_for_event(self, event_id: str) -> Optional[Dict[str, Any]]:
        """Return the my_progress entry for a given web event_id, or None."""
        my_progress = self._get_my_progress_safe()
        if not my_progress:
            return None
        for ep in my_progress.get("events", []):
            if ep.get("event_id", "") == event_id:
                return ep
        return None

    def _attempts_left_for(self, ep: Optional[Dict[str, Any]],
                           completed: bool = False) -> int:
        """Compute AttemptsLeft from stored attempts_used.

        Sources attempts_allowed from the Challenge dataclass default so that
        the value is wired through model config rather than a literal in the
        response builder.

        A fully completed event/leg reports 0 remaining attempts (backlog 19):
        the client keys its Start/Restart button on this field, and club
        championship legs must never be re-enterable once finished. Upstream
        RaceNet keeps AttemptsLeft=1 on completed OFFICIAL events because those
        are retryable by design; club legs are not.
        """
        if completed:
            return 0
        attempts_allowed = Challenge().attempts_allowed
        attempts_used = int((ep or {}).get("attempts_used", 0))
        return max(attempts_allowed - attempts_used, 0)

    def _decode_tuning_b64(self, tuning_b64: str) -> bytes:
        """Decode a stored tuning blob; fall back to the default blob if empty."""
        import base64
        try:
            tuning_bytes = base64.b64decode(tuning_b64) if tuning_b64 else b""
        except Exception:
            tuning_bytes = b""
        if not tuning_bytes:
            # Game crashes on empty/malformed TuningSetup blobs; the fallback
            # is a known-valid neutral blob, NOT an invented gameplay default.
            from .tuning import TuningBlob
            tuning_bytes = TuningBlob.default_bytes()
        return tuning_bytes

    def _build_user_progress(self, web_events: list) -> list:
        """Build Progress entries for the current user across all club events.

        One entry per event where the user has at least one completed stage.
        Used by the Clubs.GetClubs response.
        """
        if self.api_client is None:
            return []

        my_progress = self._get_my_progress_safe()
        progress_by_event: Dict[str, Any] = {}
        if my_progress:
            for ep in my_progress.get("events", []):
                eid = ep.get("event_id", "")
                if eid:
                    progress_by_event[eid] = ep

        progress: list = []
        for evt in web_events:
            evt_id = evt.get("id", "")
            if not evt_id:
                continue

            chal_id = None
            with self._state_lock:
                map_items = list(self._challenge_event_map.items())
            for k, v in map_items:
                if v == evt_id:
                    chal_id = k
                    break
            if chal_id is None:
                continue

            ep = progress_by_event.get(evt_id)
            if not ep:
                continue
            completed_stages = ep.get("completed_stages", [])
            if not completed_stages:
                continue

            total_stages_in_event = len(evt.get("stages", []))
            all_done = (
                total_stages_in_event > 0
                and len(completed_stages) >= total_stages_in_event
            )

            last_stage = completed_stages[-1]
            state_entry = self._last_state_entry(completed_stages)
            next_stage_idx = last_stage.get("stage_index", 0) + 1
            if all_done:
                stage_index_out = total_stages_in_event - 1
                state_out = 2
            else:
                stage_index_out = next_stage_idx
                state_out = 1

            vehicle_id, livery_id = self._carry_vehicle(completed_stages)
            tyre_compound = int(state_entry.get("tyre_compound", 0) or 7)
            tyres_remaining = int(state_entry.get("tyres_remaining", 0) or 2)
            if (tyre_compound >= _RX_TYRE_COMPOUND_MIN
                    and not self._vehicle_is_rx(vehicle_id)):
                # Same guard as _multi_event_progress: internal RX tyre
                # values crash a rally car on stage load / Tires UI.
                tyre_compound, tyres_remaining = 7, 2

            progress.append(self._build_progress_dict(
                challenge_id=chal_id,
                target_stage_index=stage_index_out,
                state=state_out,
                vehicle_id=vehicle_id,
                livery_id=livery_id,
                meters_driven=last_stage.get("meters_driven", 0) or 0,
                champ_time_ms=ep.get("total_time_ms", 0),
                has_repaired=bool(last_stage.get("has_repaired", False)),
                repair_penalty_ms=int(last_stage.get("repair_penalty_ms", 0) or 0),
                vehicle_damage=self._damage_from_dict(last_stage.get("vehicle_damage")),
                tyre_compound=tyre_compound,
                tyres_remaining=tyres_remaining,
                tuning_bytes=self._decode_tuning_b64(
                    state_entry.get("tuning_setup_b64", "") or ""),
                attempts_left=self._attempts_left_for(ep, completed=all_done),
            ))

        return progress

    @staticmethod
    def _clubs_hardcoded_fallback() -> Dict[str, Any]:
        """Return hardcoded test club challenges (original implementation)."""
        now = int(time.time())
        window = EntryWindow(
            visible=now - 172800, start=now - 86400,
            last_entry=now + 86400, end=now + 86400,
        )

        clubs_data = [
            (1001, "Community Rally NZ", "CommunityServer", "Community Rally - New Zealand",
             100001, Location.NEW_ZEALAND, [
                 Stage(stage_id=0, track_model_id=Track.OCEAN_BEACH,                 has_service_area=True,  leaderboard_id=3000001),
                 Stage(stage_id=1, track_model_id=Track.OCEAN_BEACH_SPRINT_REVERSE,  has_service_area=False, leaderboard_id=3000002),
                 Stage(stage_id=2, track_model_id=Track.WAIMARAMA_POINT_REVERSE,     has_service_area=True,  leaderboard_id=3000003),
                 Stage(stage_id=3, track_model_id=Track.TE_AWANGA_FORWARD,           has_service_area=False, leaderboard_id=3000004),
             ], 12),
            (1002, "Community Rally ARG", "CommunityServer", "Community Rally - Argentina",
             100002, Location.ARGENTINA, [
                 Stage(stage_id=0, track_model_id=Track.VALLE_DE_LOS_PUENTES,              has_service_area=True,  leaderboard_id=3000005),
                 Stage(stage_id=1, track_model_id=Track.VALLE_DE_LOS_PUENTES_A_LA_INVERSA, has_service_area=False, leaderboard_id=3000006),
             ], 8),
            (1003, "Community Rally ESP", "CommunityServer", "Community Rally - Spain",
             100003, Location.SPAIN, [
                 Stage(stage_id=0, track_model_id=Track.DESCENSO_POR_CARRETERA,  has_service_area=True,  leaderboard_id=3000007),
                 Stage(stage_id=1, track_model_id=Track.SUBIDA_POR_CARRETERA,    has_service_area=False, leaderboard_id=3000008),
                 Stage(stage_id=2, track_model_id=Track.COMIENZO_DE_BELLRIU,     has_service_area=True,  leaderboard_id=3000009),
             ], 15),
        ]

        challenges = []
        clubs = []
        for club_id, club_name, creator, chal_name, cid, loc, stages, entrants in clubs_data:
            clubs.append(Club(id=club_id, name=club_name, creator_name=creator,
                              amount_of_events=1).to_egonet())
            challenges.append(Challenge(
                name=chal_name, challenge_id=cid, club_id=club_id,
                events=[Event(event_id=cid, location_id=loc, stages=stages,
                              leaderboard_id=cid + 900000)],
                entry_window=window, num_entrants=entrants,
                leaderboard_id=cid + 800000,
            ).to_egonet())

        return {"ok": True, "Challenges": challenges, "Progress": [], "Clubs": clubs}

    def _resolve_my_username(self) -> Optional[str]:
        """Return the local player's web username, cached after first lookup.

        Resolved via the API token configured at server start (each player
        runs their own server bound to their DR3 account, so
        there's effectively one user per server). Returns None when no
        api_client is configured or the token check fails.
        """
        if self._my_username is not None:
            return self._my_username
        if self.api_client is None:
            return None
        try:
            username = self.api_client.test_token()
        except Exception as exc:
            print(f"[LB] test_token() raised: {exc}")
            return None
        if username:
            self._my_username = username
            print(f"[LB] Resolved local username: {username}")
        return self._my_username

    def my_account_id(self) -> int:
        """Stable AccountId for the local player.

        Hashed from the web username via :func:`stable_account_id` so the
        value matches the EgoNetId/AccountRef on the player's leaderboard
        row without any tagging step. Falls back to a labeled constant when
        no api_client is configured (local-only mode has no cross-player
        leaderboards).
        """
        username = self._resolve_my_username()
        if username:
            return stable_account_id(username)
        return _FALLBACK_ACCOUNT_ID

    def _player_rank_in(self, egonet_entries: list) -> int:
        """Return the 1-based rank of the local player's row, or 0 if absent.

        Used to populate ``PlayerRank`` in leaderboard responses. Read-only:
        per-row IDs are assigned at construction time via
        :func:`stable_account_id`, so no mutation is needed here.
        """
        me = self._resolve_my_username()
        if not me:
            return 0
        for e in egonet_entries:
            presence = e.get("Presence")
            if not isinstance(presence, dict):
                continue
            # The merged 'all' board tags display names ("Name [SIM]") — strip
            # the tag so the local player's row still matches.
            if str(presence.get("Name", "")).split(" [")[0] != me:
                continue
            rank = e.get("Rank", 0)
            return int(getattr(rank, "value", rank) or 0)
        return 0

    def _clubs_leaderboard(
        self, params: Dict[str, Any], friends: bool = False
    ) -> Dict[str, Any]:
        """Return leaderboard entries for a club championship.

        ``friends=True`` (Clubs.GetChampionshipFriendsLeaderboard) scopes the
        standings to the session's physics model; the global board mixes all
        models.
        """
        if self.api_client is None:
            return {"ok": True, "Entries": [], "Total": 0}

        club_id = params.get("ClubId")
        club_id = getattr(club_id, "value", club_id)
        start_rank = params.get("StartRank", 0)
        start_rank = getattr(start_rank, "value", start_rank)
        limit = params.get("Limit", 50)
        limit = getattr(limit, "value", limit)

        # Map numeric club_id back to web club_id string.  An unknown ClubId
        # (e.g. a club that no longer exists) yields an empty board — never
        # another club's event, which would show the wrong standings.
        #
        # The map is only populated by _clubs_from_api on a Clubs.GetClubs call
        # to THIS dispatcher object; per-worker dispatcher caches (lo_api.py)
        # mean a standings call can land on a fresh object whose map is empty,
        # which used to answer "no leaderboard entries" for a live event. Club
        # int ids are deterministic (_stable_int_id, md5-based), so one
        # get_clubs() reply rebuilds every mapping — fetch it once (falling
        # back to the last snapshot this dispatcher saw) and use the same
        # reply for the active-event lookup below.
        web_club_id = self._club_id_map.get(club_id)
        data: Optional[Dict[str, Any]] = None
        if self.api_client is not None:
            try:
                data = self.api_client.get_clubs()
            except Exception as exc:
                print(f"[CLUB_LB] fetch clubs failed: {exc}")
        if data is None:
            data = self._clubs_snapshot

        if web_club_id is None and data:
            for wclub in data.get("clubs", []):
                sid = wclub.get("id")
                if not sid:
                    continue
                club_int = _stable_int_id(sid, base=2000)
                self._club_id_map.setdefault(club_int, sid)
                if club_int == club_id:
                    web_club_id = sid
                    break

        event_id = None
        if web_club_id and data:
            for e in data.get("events", []):
                if e.get("club_id") == web_club_id and e.get("active"):
                    event_id = e.get("id")
                    break

        entries = []
        if event_id:
            try:
                entries = self.api_client.get_leaderboard(
                    event_id,
                    physics=self._current_physics if friends else None,
                ) or []
            except Exception as exc:
                print(f"[CLUB_LB] get_leaderboard({event_id}) failed: {exc}")

        # The web leaderboard is ordered by total time; championship
        # standings are ordered by points. The sort is stable, so drivers on
        # equal points keep their fastest-first order as the tiebreak.
        entries = sorted(entries, key=lambda e: -int(e.get("points", 0) or 0))

        # Convert to EgoNet format — ChampionshipLeaderboard entries use a
        # different structure than time-trial entries: Points instead of time.
        #
        # Presence rows mirror the proxied upstream captures for this endpoint
        # (captures/20260410-2034*.json, club 377197): every row is the
        # cross-platform form — IsCrossPlatform=true, NetworkId=0,
        # EgoNetId=-2, AccountRef=<account id or 0>. -2 is the sentinel the
        # game reads as "use the inline Name"; a cross-platform row with a
        # real-looking EgoNetId makes the game try to resolve the presence
        # instead, and it falls back to the "Dirt Player" placeholder when
        # that fails. Upstream's own row had AccountRef=0 too, so the own-row
        # match on this endpoint comes from PlayerRank, not AccountRef.
        egonet_entries = []
        for i, e in enumerate(entries[start_rank:start_rank + limit]):
            uname = e.get("username", "Unknown")
            acc = stable_account_id(uname)
            egonet_entries.append({
                "Presence": {
                    "Name": uname,
                    "IsCrossPlatform": True,
                    "NetworkId": 0,
                    "EgoNetId": Int64(-2),
                    "AccountRef": Int64(acc),
                },
                "Points": e.get("points", 0),
                "Rank": start_rank + i + 1,
                "IsVIP": False,
                "Nationality": UInt32(e.get("nationality_id", 0)),
            })

        player_rank = self._player_rank_in(egonet_entries)
        print(f"[CLUB_LB] club_id={club_id} event={event_id} returning "
              f"{len(egonet_entries)} entries player_rank={player_rank}")
        return {
            "ok": True,
            "TotalEntries": len(entries),
            "Entries": egonet_entries,
            "PlayerRank": player_rank,
        }

    @staticmethod
    def _announcements(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream returns just {"Announcements": []}
        return {
            "ok": True,
            "Announcements": [],
        }

    @staticmethod
    def _localisation(params: Dict[str, Any]) -> Dict[str, Any]:
        keys = params.get("keys", [])
        return {"ok": True, "strings": {key: key for key in keys}}

    # Fallback bogey when the web side returns no per-stage list (pre-bogeys
    # deploy or a failed fetch): the 15-minute sprint-stage "max stage time".
    _DEFAULT_STAGE_BOGEY_MS = 15 * 60 * 1000

    @staticmethod
    def _stage_state(s: Optional[Dict[str, Any]],
                     physics: Optional[str] = None) -> Tuple[bool, bool]:
        """Classify one stored stage entry for board scoring.

        Returns ``(attempted, finished)``: ``attempted`` when the stage carries
        a time — a DNF close-out counts, it still holds the partial wreck time
        or the pre-persisted time-limit value; ``finished`` only for a clean
        finish (time > 0 AND race_status == 0). With a physics scope, only a
        stage run under that model qualifies for either (untagged runs are
        vanilla clients = 'orig'); out-of-scope stages behave like never
        driven. Mirrors app/scoring.py ``_stage_finished`` + the physics
        matching in ``entries_filtered_by_physics``."""
        if not s:
            return False, False
        if physics is not None and (s.get("physics") or "orig") != physics:
            return False, False
        t = int(s.get("time_ms", 0) or 0)
        if t <= 0:
            return False, False
        rs = int(s.get("race_status", 0) or 0)
        return True, rs == 0

    @staticmethod
    def _losplits_ms(splits: Any) -> List[int]:
        """Stored per-sector splits (SECONDS, penalty in the last sector) as
        the integer-millisecond list the DLL's LoSplits field wants: each
        sector ×1000 rounded, at most 12 values, nothing stored -> []. The
        DLL does the cumulative sums itself (P1 = s1, P2 = s1 + s2)."""
        out: List[int] = []
        if isinstance(splits, (list, tuple)):
            for s in splits:
                try:
                    v = int(round(float(s) * 1000))
                except (TypeError, ValueError):
                    continue
                out.append(max(0, v))
                if len(out) >= 12:
                    break
        return out

    @staticmethod
    def _cap_entries_at_stage(
        entries: List[Dict[str, Any]],
        cutoff_stage_index: int,
        start_stage_index: int = 0,
        bogeys: Optional[List[int]] = None,
        physics: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Cap a championship board at a stage, scoring it the way the web's
        per-stage board scores (app/results_view.py stage mode): a clean finish
        AND a DNF close-out both score their real ``time_ms + penalties_ms`` —
        an in-game entry has no status field, so a DNF can only look right
        through its time and its position — while a never-attempted stage
        scores that flat ordinal's bogey from ``bogeys``.

        Each kept entry is a shallow copy annotated with ``partial_total_ms``
        and ``partial_dnf`` (at least one in-range stage not cleanly finished).
        ``start_stage_index`` is the flat ordinal of the first stage of the
        rally being viewed, so a multi-location rally shows each rally's own
        times instead of a running championship total. An entry is kept when it
        attempted at least one in-range stage (the web cumulative board's
        inclusion rule) — so a driver who DNF'd stays on the board instead of
        vanishing, or worse, showing a partial time as a finish. The result is
        sorted clean-finishers-first, then by total (the web board's
        ``(dnf, score)`` order), so a DNF can never outrank a real finisher on
        the capped board; its TimeDiff is floored at 1ms at the call site for
        the same reason (a negative diff would render it faster than the
        winner, and zero would render it tied with the winner).
        """
        kept: List[Dict[str, Any]] = []
        start_stage_index = max(0, start_stage_index)
        span = cutoff_stage_index - start_stage_index + 1
        for e in entries:
            stages = e.get("stages") or []
            # No length guard: a driver's stages array is padded only to the
            # furthest stage they submitted, so ordinals past it are "never
            # driven" and score their bogey — exactly like the web board.
            total = 0
            done = 0
            ran = False
            for i in range(start_stage_index, cutoff_stage_index + 1):
                s = stages[i] if i < len(stages) else None
                attempted, finished = RpcDispatcher._stage_state(s, physics)
                if attempted:
                    ran = True
                    # Real time for both clean finishes and DNF close-outs —
                    # a wrecked stage still holds its partial StageTime (the
                    # web's stage board shows exactly this).
                    total += int(s.get("time_ms", 0) or 0) \
                        + int(s.get("penalties_ms", 0) or 0)
                else:
                    total += (bogeys[i] if bogeys and i < len(bogeys)
                              else RpcDispatcher._DEFAULT_STAGE_BOGEY_MS)
                if finished:
                    done += 1
            if not ran:
                continue
            capped = dict(e)
            capped["partial_total_ms"] = total
            capped["partial_dnf"] = done < span
            kept.append(capped)
        kept.sort(key=lambda x: (x["partial_dnf"], x["partial_total_ms"]))
        return kept

    @staticmethod
    def _adjusted_total(e: Dict[str, Any], bogeys: List[int]) -> int:
        """The web's championship-total semantics over ALL flat stages
        (app/scoring.py ``adjusted_total_ms``): clean finishes score time +
        penalties, DNF close-outs and unfinished stages score the stage's
        bogey. Used for uncapped full-event boards, where the stored
        ``total_time_ms`` is a raw sum that would count DNF partials as
        finishes."""
        stages = e.get("stages") or []
        total = 0
        for i, bogey in enumerate(bogeys):
            s = stages[i] if i < len(stages) else None
            attempted, finished = RpcDispatcher._stage_state(s)
            if finished:
                total += int(s.get("time_ms", 0) or 0) \
                    + int(s.get("penalties_ms", 0) or 0)
            else:
                total += bogey
        return total

    def _leaderboard(
        self, params: Dict[str, Any], friends: bool = False
    ) -> Dict[str, Any]:
        # Global boards mix every physics model; the friends tab scopes to
        # this session's model (LO traffic only — vanilla is always None).
        # The 'all' path (/lo/all/) asks for the merged board on BOTH tabs:
        # one row per player, their fastest run across all four models.
        if self._current_physics == "all":
            board_physics = "all"
        else:
            board_physics = self._current_physics if friends else None
        if self.api_client is None:
            return {"ok": True, "TotalEntries": 0, "Entries": [], "PlayerRank": 0}

        # LeaderboardId from params — unwrap the EgoNet type wrapper
        lb_id = params.get("LeaderboardId") or params.get("leaderboard_id")
        lb_id = getattr(lb_id, "value", lb_id)
        if lb_id is None:
            return {"ok": True, "TotalEntries": 0, "Entries": [], "PlayerRank": 0}

        # ── Time Trial leaderboard ──────────────────────────────────────────
        if lb_id in self._tt_lb_map:
            vclass, track, conditions, category = self._tt_lb_map[lb_id]
            print(f"[LB] Time-trial lb_id={lb_id} -> "
                  f"vclass={vclass} track={track} conditions={conditions} cat={category}")
            try:
                entries = self.api_client.get_time_trial_leaderboard(
                    vclass, track, conditions, category,
                    physics=board_physics
                )
            except Exception as exc:
                print(f"[LB] get_time_trial_leaderboard raised: {exc}")
                entries = []

            # X-LO-Board (DLL 0.7.50+): "all" swaps the merged board's
            # "Name [SIM]" suffix for a plain name + LoPhysics key (the DLL
            # renders the model itself, in the player's language); "splits"
            # adds per-sector LoSplits to every row when the game's own
            # SortCumulative field is false (it always is on TT boards). No
            # header → the reply is byte-identical to pre-0.7.50.
            feats = self._lo_board_features
            sort_cum = params.get("SortCumulative")
            sort_cum = getattr(sort_cum, "value", sort_cum)
            want_splits = "splits" in feats and sort_cum is False
            all_carry_physics = "all" in feats and board_physics == "all"
            applied: set = set()
            if want_splits:
                applied.add("splits")
            # "all" is listed on MOD-CONTENT boards only (ids 14,000,000 –
            # 14,089,999): vanilla TT boards have no All view.
            if "all" in feats and 14_000_000 <= lb_id <= 14_089_999:
                applied.add("all")

            egonet_entries = []
            leader_ms = entries[0].get("stage_time_ms", 0) if entries else 0
            for e in entries:
                time_ms = e.get("stage_time_ms", 0)
                vid     = int(e.get("vehicle_id", 0) or 0)
                lid     = int(e.get("livery_id", 0) or 0)
                nat     = int(e.get("nationality_id", 0) or 0)
                rank    = int(e.get("rank", 0))
                uname   = e.get("username", "Unknown")
                acc     = stable_account_id(uname)
                row: Dict[str, Any] = {}
                if all_carry_physics:
                    # Plain Name + LoPhysics — the DLL strips the key before
                    # the game reads the reply (same as it strips physics).
                    row["LoPhysics"] = str(e.get("physics") or "").lower()
                elif board_physics == "all":
                    # The merged board tags each line with the model its best
                    # came from: "Name [SIM]".
                    tag = str(e.get("physics") or "").upper()
                    if tag:
                        uname = f"{uname} [{tag}]"
                if want_splits:
                    row["LoSplits"] = self._losplits_ms(e.get("splits"))
                egonet_entries.append({
                    "Presence": {
                        "Name": uname,
                        "IsCrossPlatform": False,
                        "NetworkId": 0,
                        "EgoNetId": Int64(acc),
                        "AccountRef": Int64(acc),
                    },
                    "PersonalBest":   Int64(time_ms),
                    "CumulativeBest": Int64(time_ms),
                    "TimeDiff":       Int64(time_ms - leader_ms),
                    "Rank":           rank,
                    "VehicleId":      UInt32(vid),
                    "IsFounder":      False,
                    "IsVIP":          False,
                    "Nationality":    UInt32(nat),
                    # The row's stored ghost (GhostCar.Download serves it);
                    # the game skips rows without one.
                    "GhostAvailable": bool(e.get("has_ghost")),
                    "LiveryId":       UInt32(lid),
                    **row,
                })
            self._lo_board_reply = (
                ", ".join(f for f in feats if f in applied) or None)
            player_rank = self._player_rank_in(egonet_entries)
            return {
                "ok": True,
                "TotalEntries": len(egonet_entries),
                "Entries": egonet_entries,
                "PlayerRank": player_rank,
            }

        # ── Club / championship leaderboard ────────────────────────────────
        # Three LeaderboardId schemes are served to the game, all derived from
        # the championship's BASE challenge id:
        #   challenge-level  (base + event_index) + 800000   (Challenge.leaderboard_id)
        #   stage-level      base*10 + event_index*1_000_000 + stage_index
        #   event-level      base + 900000 + event_index*10_000_000  (Event.leaderboard_id)
        # Try each in turn.
        # Flat-ordinal range of the rally (sub-event) this board belongs to.
        # Each rally of a championship is served as its own challenge, so its
        # boards must only ever total that rally's stages. range_count None
        # means "single-event / unknown": the whole flat list is one rally.
        # Layouts fetched during THIS request only (one web call per event);
        # nothing is kept across requests so a championship edit is always
        # picked up on the next call.
        layouts: Dict[str, List[int]] = {}

        def layout_of(eid: str) -> List[int]:
            if eid not in layouts:
                layouts[eid] = self._champ_layout(eid)
            return layouts[eid]

        def decode_lb():
            event_id: Optional[str] = None
            stage_index_for_lb: Optional[int] = None  # stage-level: FLAT ordinal
            range_start = 0
            range_count: Optional[int] = None

            chal_id = lb_id - 800000 if lb_id >= 800000 else None
            if chal_id and chal_id in self._challenge_event_map:
                event_id = self._challenge_event_map[chal_id]
                sub = self._challenge_subevent_map.get(chal_id)
                if sub is not None:
                    range_start, range_count = self._subevent_range(
                        event_id, sub, layout_of(event_id))
            elif (
                (lb_id // 10) in self._challenge_event_map
                and self._challenge_subevent_map.get(lb_id // 10, 0) == 0
            ):
                # Stage ids are derived from the championship's BASE challenge
                # id (sub-event 0). A served challenge id for sub-event k is
                # base+k, so only a base id can be decoded this way; anything
                # else goes through the general decode below.
                event_id = self._challenge_event_map[lb_id // 10]
                stage_index_for_lb = lb_id % 10  # event 0: flat ordinal == stage index
                if (lb_id // 10) in self._challenge_subevent_map:
                    range_start, range_count = self._subevent_range(
                        event_id, 0, layout_of(event_id))

            # Event-level id served on Event.leaderboard_id. Upstream RaceNet
            # instead points it at the rally's last stage id; we serve a
            # distinct scheme, so it needs its own decode. No single-stage
            # cutoff: the board is capped at the player's progress inside the
            # rally (see the cutoff logic below).
            if event_id is None:
                with self._state_lock:
                    map_items = [(cid, eid, self._challenge_subevent_map.get(cid, 0))
                                 for cid, eid in self._challenge_event_map.items()]
                for cid, eid, sub_off in map_items:
                    base = cid - sub_off
                    diff = lb_id - (base + 900000)
                    if diff < 0 or diff % 10_000_000 != 0:
                        continue
                    ei = diff // 10_000_000
                    layout = layout_of(eid)
                    if ei >= len(layout):
                        continue
                    event_id = eid
                    range_start, range_count = self._subevent_range(
                        eid, ei, layout)
                    break

            # Championship stage id: base_chal_id*10 + event_index*1_000_000
            # + stage_index. The map holds the SERVED id (base + event_index),
            # so recover the base first. Resolve to a FLAT ordinal so the
            # cutoff/pre-persist land on the right stage.
            if event_id is None:
                with self._state_lock:
                    map_items = [(cid, eid, self._challenge_subevent_map.get(cid, 0))
                                 for cid, eid in self._challenge_event_map.items()]
                for cid, eid, sub_off in map_items:
                    base = cid - sub_off
                    diff = lb_id - base * 10
                    if diff < 0:
                        continue
                    ei, si = divmod(diff, 1_000_000)
                    if ei >= 100 or si >= 100:
                        continue
                    layout = layout_of(eid)
                    if ei >= len(layout) or si >= layout[ei]:
                        continue
                    event_id = eid
                    range_start = sum(layout[:ei])
                    range_count = layout[ei]
                    stage_index_for_lb = range_start + si
                    break

            return event_id, stage_index_for_lb, range_start, range_count

        (event_id, stage_index_for_lb,
         range_start, range_count) = decode_lb()

        # Fallback: the id decoded nowhere — the game may hold a cached id
        # from before a restart (the maps are in-memory only). Refresh them
        # once and retry; if it still doesn't decode, return an empty board.
        # Never guess another club's event: that would show the player
        # someone else's leaderboard with unscoped championship totals.
        if not event_id:
            try:
                self._clubs_from_api()
                self._official_challenges_from_api()
            except Exception as exc:
                print(f"[LB] Fallback refresh failed: {exc}")
            (event_id, stage_index_for_lb,
             range_start, range_count) = decode_lb()

        if not event_id:
            print(f"[LB] lb_id={lb_id} decoded to no known event; "
                  f"returning empty board")
            return {"ok": True, "TotalEntries": 0, "Entries": [],
                    "PlayerRank": 0}

        # Multi-Location Rally boards show running championship totals: sum
        # from flat stage 0 and cap at the player's overall progress instead
        # of this leg's range (backlog 38). The cutoff logic below then works
        # unchanged with the whole flat list as its range.
        if self._event_mode(event_id) == "multi":
            range_start, range_count = 0, None

        # Pre-persist the player's just-completed stage time, if any.
        # The game queries this leaderboard AFTER the stage finishes but
        # BEFORE RaceNetChallenges.StageComplete fires (the player views
        # the standings before dismissing them, which is when StageComplete
        # actually goes out). The request body carries PlayerBest (this
        # stage's time, ms) and PlayerCumulBest (cumulative), so we can
        # persist the time now and let the eventual StageComplete update
        # the same entry with damage/mud. Pass only what we actually know
        # — the rest of the stage entry is preserved by the web side from
        # the stage-begin in_progress data.
        player_best_ms = int(getattr(params.get("PlayerBest", 0), "value",
                                     params.get("PlayerBest", 0)) or 0)
        if (
            player_best_ms > 0
            and stage_index_for_lb is not None
            and event_id
        ):
            try:
                self.api_client.submit_stage(
                    event_id=event_id,
                    username="",  # web side resolves from token
                    stage_index=stage_index_for_lb,
                    time_ms=player_best_ms,
                )
                print(f"[LB] Pre-persisted player time from leaderboard query: "
                      f"event={event_id} stage={stage_index_for_lb} "
                      f"time_ms={player_best_ms}")
            except Exception as exc:
                print(f"[LB] Pre-persist raised: {exc}")

        # Friends boards scope to the session's physics model (item C);
        # global boards mix every model. Vanilla clients have _current_physics
        # None either way and get every model mixed.
        try:
            entries, bogeys = self.api_client.get_leaderboard_full(
                event_id, physics=board_physics)
        except Exception as exc:
            print(f"[LB] api_client.get_leaderboard({event_id}) raised: {exc}")
            entries, bogeys = [], []

        # Determine the cutoff stage for capping opponents' totals. For
        # stage-level leaderboard requests the cutoff is encoded in lb_id.
        # For event-level requests we use the requesting user's max
        # completed stage so opponents who finished more stages don't look
        # artificially slower. cutoff=None means "no cap" (full totals).
        cutoff: Optional[int] = None
        range_end = (range_start + range_count) if range_count else None
        if stage_index_for_lb is not None:
            cutoff = stage_index_for_lb
        else:
            me = self._resolve_my_username()
            if me:
                my_entry = next(
                    (e for e in entries if e.get("username") == me), None
                )
                if my_entry:
                    max_idx = -1
                    for i, s in enumerate(my_entry.get("stages") or []):
                        if i < range_start or (range_end is not None and i >= range_end):
                            continue
                        if s and int(s.get("time_ms", 0) or 0) > 0:
                            max_idx = i
                    if max_idx >= 0:
                        cutoff = max_idx
            # A rally the player hasn't started yet: show the finished-rally
            # standings rather than the whole championship's running totals.
            if cutoff is None and range_end is not None:
                cutoff = range_end - 1

        # 'all' (the /lo/all/ merged board) is unscoped — the entry set is
        # already one row per player with every model mixed.
        cap_physics = None if board_physics == "all" else board_physics
        if cutoff is not None:
            source = self._cap_entries_at_stage(
                entries, cutoff, range_start, bogeys=bogeys, physics=cap_physics)
            use_partial = True
        else:
            source = entries
            use_partial = False

        # X-LO-Board (DLL 0.7.50+): the "stage" feature re-shapes a
        # STAGE-LEVEL club board into the DLL's Stage view. Both its views
        # carry this stage's PersonalBest + TimeDiff on every row, and
        # CumulativeBest/CumulativeDiff become the championship total up to
        # and including this stage (the legacy shape below mirrors
        # PersonalBest into CumulativeBest). SortCumulative=true keeps today's
        # ranking (by that cumulative total); SortCumulative=false ranks by
        # this stage's time and lists only the rows with a result on it —
        # DNF rows scored by the item-8 synthetic time. "splits" (also only
        # with SortCumulative=false) adds per-sector LoSplits. Event-level
        # boards (no stage index) and no-header requests keep the legacy
        # shape byte-identical.
        feats = self._lo_board_features
        sort_cum = params.get("SortCumulative")
        sort_cum = getattr(sort_cum, "value", sort_cum)
        stage_view = "stage" in feats and stage_index_for_lb is not None
        want_splits = stage_view and "splits" in feats and sort_cum is False
        pb_ranking = stage_view and sort_cum is False

        if not stage_view:
            def row_total(e: Dict[str, Any]) -> int:
                if use_partial:
                    return int(e["partial_total_ms"])
                if cap_physics is None and bogeys:
                    # Uncapped full-event board without a physics scope: the
                    # stored total is a raw sum that counts DNF partials as
                    # finishes — score the web's adjusted total instead.
                    # Physics-scoped rows already carry their filtered
                    # (bogey-adjusted) total in total_time_ms.
                    return self._adjusted_total(e, bogeys)
                return int(e.get("total_time_ms", 0) or 0)

            leader_ms = row_total(source[0]) if source else 0

            egonet_entries = []
            for i, e in enumerate(source):
                total_ms = row_total(e)
                vehicle_id = e.get("vehicle_id", 0)
                if not isinstance(vehicle_id, int):
                    vehicle_id = 0
                uname = e.get("username", "Unknown")
                acc = stable_account_id(uname)
                diff_ms = total_ms - leader_ms
                if use_partial and e.get("partial_dnf"):
                    # A DNF row's real partial time can sit BELOW the
                    # leader's total; a negative TimeDiff would render it
                    # faster than the winner, and zero renders it tied with
                    # the winner — so keep the real gap when positive and
                    # floor the rest at 1ms (the web board leaves DNF diffs
                    # blank).
                    diff_ms = max(1, diff_ms)
                egonet_entries.append({
                    "Presence": {
                        "Name": uname,
                        "IsCrossPlatform": False,
                        "NetworkId": Int64(0),
                        "EgoNetId": Int64(acc),
                        "AccountRef": Int64(acc),
                    },
                    "PersonalBest":   Int64(total_ms),
                    "CumulativeBest": Int64(total_ms),
                    "TimeDiff":       Int64(diff_ms),
                    "Rank":           (i + 1) if use_partial else e.get("rank", i + 1),
                    "VehicleId":      UInt32(vehicle_id),
                    "IsFounder":      False,
                    "IsVIP":          False,
                    # Game nationality ids are passed through as-is: the game
                    # renders its own flag from them (backlog 40).
                    "Nationality":    UInt32(int(e.get("nationality_id", 0) or 0)),
                    "GhostAvailable": False,
                    "LiveryId":       UInt32(0),
                })
        else:
            flat = stage_index_for_lb
            limit_ms = self._stage_limit_for_flat(event_id, flat)

            def _stage_at(e: Dict[str, Any]) -> Tuple[bool, bool, int, Any]:
                """(attempted, finished, time_ms+penalties_ms, splits) of the
                viewed stage for one entry, physics-scoped like the board."""
                stages = e.get("stages") or []
                s = stages[flat] if flat < len(stages) else None
                attempted, finished = self._stage_state(s, cap_physics)
                t = 0
                sp: Any = []
                if attempted:
                    t = (int(s.get("time_ms", 0) or 0)
                         + int(s.get("penalties_ms", 0) or 0))
                    sp = s.get("splits") or []
                return attempted, finished, t, sp

            # Item-8 DNF scoring (Dec 31 decision): a DNF row's stage time is
            # the slowest finisher + 10%, never above the game's per-stage
            # limit (the CSV value; 0 = unknown — e.g. mod routes — in which
            # case the +10% stands uncapped). While nobody has finished, the
            # game's limit applies; without a known limit the stored
            # close-out time is all there is to show.
            finish_times: List[int] = []
            for e in entries:
                a, f, t, _sp = _stage_at(e)
                if a and f and t > 0:
                    finish_times.append(t)
            dnf_ms: Optional[int] = None
            if finish_times:
                dnf_ms = int(round(max(finish_times) * 1.1))
                if limit_ms > 0:
                    dnf_ms = min(dnf_ms, limit_ms)
            elif limit_ms > 0:
                dnf_ms = limit_ms
            fastest = min(finish_times) if finish_times else None

            view_rows: List[Dict[str, Any]] = []
            for e in source:
                attempted, finished, t, sp = _stage_at(e)
                if not attempted:
                    if pb_ranking:
                        continue  # the PB view lists this stage's results only
                    pb, is_dnf = 0, False
                elif finished:
                    pb, is_dnf = t, False
                else:
                    # DNF on this stage: the item-8 synthetic time (falling
                    # back to the stored close-out time when the synthetic
                    # is undefined — no finishers and no known limit).
                    pb, is_dnf = (dnf_ms if dnf_ms is not None else t), True
                view_rows.append({
                    "e": e,
                    "dnf": is_dnf,
                    "pb": pb,
                    "cb": int(e.get("partial_total_ms", 0) or 0),
                    "stage_diff": (max(0, pb - fastest)
                                   if pb > 0 and fastest is not None
                                   else 0),
                    "cum_dnf": bool(e.get("partial_dnf")),
                    "splits": self._losplits_ms(sp) if want_splits else None,
                })
            if pb_ranking:
                # Clean finishers first, then the DNF rows — each by stage
                # time, mirroring the capped board's (dnf, total) order.
                view_rows.sort(key=lambda r: (r["dnf"], r["pb"]))
            # The cumulative leader is the best total among the rows THIS
            # view actually shows (the PB view drops the un-attempted rows).
            leader_cb = min(r["cb"] for r in view_rows) if view_rows else 0

            egonet_entries = []
            for i, r in enumerate(view_rows):
                e = r["e"]
                uname = e.get("username", "Unknown")
                acc = stable_account_id(uname)
                vehicle_id = e.get("vehicle_id", 0)
                if not isinstance(vehicle_id, int):
                    vehicle_id = 0
                cb = r["cb"]
                cum_diff = cb - leader_cb
                if r["cum_dnf"]:
                    # Same rationale as the legacy DNF floor: a negative gap
                    # would render the row ahead of the cumulative leader.
                    cum_diff = max(1, cum_diff)
                row: Dict[str, Any] = {"CumulativeDiff": Int64(cum_diff)}
                if r["splits"] is not None:
                    row["LoSplits"] = r["splits"]
                egonet_entries.append({
                    "Presence": {
                        "Name": uname,
                        "IsCrossPlatform": False,
                        "NetworkId": Int64(0),
                        "EgoNetId": Int64(acc),
                        "AccountRef": Int64(acc),
                    },
                    "PersonalBest":   Int64(r["pb"]),
                    "CumulativeBest": Int64(cb),
                    "TimeDiff":       Int64(r["stage_diff"]),
                    "Rank":           i + 1,
                    "VehicleId":      UInt32(vehicle_id),
                    "IsFounder":      False,
                    "IsVIP":          False,
                    "Nationality":    UInt32(int(e.get("nationality_id", 0) or 0)),
                    "GhostAvailable": False,
                    "LiveryId":       UInt32(0),
                    **row,
                })
            applied = {"stage"}
            if want_splits:
                applied.add("splits")
            self._lo_board_reply = (
                ", ".join(f for f in feats if f in applied) or None)

        player_rank = self._player_rank_in(egonet_entries)
        return {
            "ok": True,
            "TotalEntries": len(egonet_entries),
            "Entries": egonet_entries,
            "PlayerRank": player_rank,
        }

    def _time_trial_id(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Handle TimeTrial.GetLeaderboardId.

        Returns a stable numeric LeaderboardId for the (vclass, track,
        conditions, category) 4-tuple.  When api_client is available, the ID
        is fetched from the web server so it stays consistent across restarts.
        Falls back to a local md5-based hash when no api_client is set.
        """
        def _extract(key: str) -> int:
            v = params.get(key, 0)
            return int(getattr(v, "value", v) or 0)

        vclass     = _extract("VehicleClassId")
        track      = _extract("TrackModelId")
        conditions = _extract("ConditionsId")
        category   = _extract("Category")

        tt_tuple = (vclass, track, conditions, category)
        self._last_tt_request = tt_tuple
        # Arm the telemetry run clock when a time-trial circuit loads, so the
        # PostTime that follows claims the UDP run for this circuit.
        self._telemetry_arm_wall = time.time()

        if self.api_client is not None:
            try:
                lb_id = self.api_client.get_time_trial_leaderboard_id(
                    vclass, track, conditions, category
                )
                if lb_id is not None:
                    self._tt_lb_map[lb_id] = tt_tuple
                    print(f"[TT] GetLeaderboardId vclass={vclass} track={track} "
                          f"conditions={conditions} cat={category} -> lb_id={lb_id}")
                    return {"ok": True, "ShouldPost": True, "LeaderboardId": Int64(lb_id)}
            except Exception as exc:
                print(f"[TT] get_time_trial_leaderboard_id raised: {exc}")

        # Local fallback: deterministic hash in the 4_000_000 base range
        lb_id = _stable_int_id(
            f"tt-{vclass}-{track}-{conditions}-{category}", base=4_000_000
        )
        self._tt_lb_map[lb_id] = tt_tuple
        print(f"[TT] GetLeaderboardId (local) vclass={vclass} track={track} "
              f"conditions={conditions} cat={category} -> lb_id={lb_id}")
        return {"ok": True, "ShouldPost": True, "LeaderboardId": Int64(lb_id)}

    def _ghost_download(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Handle GhostCar.Download — the stored ghost of one TT board entry.

        The game fires this in the time-trial loading step (after
        TimeTrial.GetLeaderboardId), once per rival whose ghost it wants to
        race; entries with AccountRef 0 are skipped client-side. LeaderboardId
        + AccountRef identify the displayed row and the /lo/ path prefix scopes
        it like that board ('all' = merged across models, a real model
        restricts to it). The reply carries the exact GHST blob stored from
        that driver's fastest run in scope — an empty blob when nothing is on
        file (the client then skips the ghost)."""
        def _extract(key: str) -> int:
            v = params.get(key, 0)
            return int(getattr(v, "value", v) or 0)

        lb_id = _extract("LeaderboardId")
        account_ref = _extract("AccountRef")
        if self.api_client is None or lb_id <= 0 or account_ref <= 0:
            return {"ok": True, "GhostData": b""}
        physics = self._current_physics if self._current_physics in (
            "orig", "rev", "sim", "epm", "all") else None
        ghost_b64 = self.api_client.get_time_trial_ghost(
            lb_id, account_ref, physics=physics)
        if not ghost_b64:
            print(f"[GHOST] no stored ghost for lb_id={lb_id} ref={account_ref}")
            return {"ok": True, "GhostData": b""}
        try:
            blob = base64.b64decode(ghost_b64)
        except Exception as exc:
            print(f"[GHOST] undecodable ghost payload: {exc}")
            return {"ok": True, "GhostData": b""}
        print(f"[GHOST] serving {len(blob)} bytes for lb_id={lb_id} "
              f"ref={account_ref}")
        return {"ok": True, "GhostData": blob}

    def _post_time(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Handle TimeTrial.PostTime.

        The game fires this after EVERY completed stage — club, official and
        time trials (identical payload shape, always carrying the run's ghost).
        Every one of them is recorded locally as the driver's personal best for
        car + track + conditions; in default mode the request is also proxied
        to EGO's global board untouched.

        Splits come from the UDP run just driven, claimed HERE because for
        official/TT runs the StageComplete that follows carries no telemetry:
        they are stashed per vehicle and handed to the merge feed when that
        StageComplete arrives (httpd._record_proxy_stats). While a club stage
        on this track is open the claim is skipped — the club StageComplete
        path owns that run (#49) and feeds its splits into the same best row
        via equal-time absorption seconds later.
        """
        def _extract(key: str, default: Any = 0) -> Any:
            v = params.get(key, default)
            return getattr(v, "value", v)

        vehicle_id    = int(_extract("VehicleId", 0) or 0)
        livery_id     = int(_extract("LiveryId", 0) or 0)
        track         = int(_extract("TrackModelId", 0) or 0)
        nationality   = int(_extract("NationalityId", 0) or 0)
        conditions    = int(_extract("ConditionsId", 0) or 0)
        category      = int(_extract("Category", 0) or 0)
        using_wheel   = bool(_extract("UsingWheel", False))
        using_assists = bool(_extract("UsingAssists", False))
        stage_time_f  = float(_extract("StageTime", 0.0) or 0.0)
        stage_time_ms = int(stage_time_f * 1000)

        # Club stage in progress on this track: its StageComplete (seconds
        # later) owns the UDP run — record the best + ghost here without
        # claiming it, so that path's splits still land (#49).
        club_stage = self._club_stage_open_on(track)

        # Ghost data is a raw bytes blob in the EgoNet params
        import base64
        ghost_raw = params.get("GhostData", b"")
        if isinstance(ghost_raw, (bytes, bytearray)):
            ghost_b64 = base64.b64encode(ghost_raw).decode("ascii")
        else:
            ghost_b64 = str(ghost_raw)

        # VehicleClassId is not sent in PostTime — the per-car catalog is
        # authoritative; fall back to the cached GetLeaderboardId call (real
        # time trials) when the car is unknown, and to 0 if that is empty too.
        vclass = VEHICLES[vehicle_id]["class"] if vehicle_id in VEHICLES else 0
        if vclass == 0 and self._last_tt_request is not None:
            vclass = self._last_tt_request[0]

        entry_id = secrets.token_hex(8)

        # Real per-run distance (and, on rally tracks, per-segment splits) from
        # the UDP run just driven on this circuit. Rally tracks resolve a split
        # count from their max-time limit; rallycross circuits (no laps in
        # PostTime) stay unmapped -> no splits, but distance is still measured:
        # TTs send no StageComplete RPC, so without it the web falls back to the
        # snapshot's cumulative camera counters.
        tt_splits: Optional[List[float]] = None
        tt_distance: Optional[int] = None
        tt_penalty_ms = 0
        if not club_stage and self.telemetry is not None and stage_time_ms > 0:
            # Every completed run since the arm wall — on a multi-lap circuit
            # that is one per lap (the last of them is exactly what
            # take_run_since used to return).
            runs = self.telemetry.take_runs_since(self._telemetry_arm_wall)
            if runs:
                run = runs[-1]
                # Wrap-aware: on a multi-lap rallycross circuit F_DIST resets at
                # the line each lap, so max_distance() would see only one lap of
                # an N-lap run.
                measured = run.total_distance() or run.track_length_m
                if measured > 0:
                    tt_distance = int(round(measured))
                n_tt = split_count_for_track(track) or split_count_for_limit(stage_limit_ms(track))
                if n_tt:
                    segs = run.segment_times(n_tt)
                    if segs:
                        tt_splits = scale_segments_to_total(
                            segs, stage_time_ms / 1000.0)
                # Penalties the game baked into the reported StageTime (jump
                # start / car reset / over-time) — official/TT runs get no
                # decomposition anywhere else, so detect them here on the same
                # claim. Same two sources + 4s floor as the club path; a
                # detection failure must never break the PostTime.
                try:
                    if len(runs) == 1:
                        tt_penalty_ms = self._stage_penalty_ms(
                            run, stage_time_ms)
                    else:
                        tt_penalty_ms = self._stage_penalty_ms_multi(
                            runs, stage_time_ms)
                except Exception as exc:
                    print(f"[TT] penalty detection raised: {exc}")
            else:
                self._warn_no_telemetry()

        # Stash the splits + distance + penalties for the StageComplete that
        # follows (official/TT runs are proxied — their merge feed is the only
        # on-ramp to stage_runs).
        if not club_stage and vehicle_id:
            self._stash_posttime_splits(vehicle_id, tt_splits)
            if tt_distance is not None:
                self._stash_posttime_distance(vehicle_id, tt_distance)
            if tt_penalty_ms > 0:
                self._stash_posttime_penalty(vehicle_id, tt_penalty_ms)

        if self.api_client is not None and stage_time_ms > 0:
            try:
                ok = self.api_client.submit_time_trial(
                    vehicle_class_id=vclass,
                    track_model_id=track,
                    conditions_id=conditions,
                    category=category,
                    vehicle_id=vehicle_id,
                    livery_id=livery_id,
                    stage_time_ms=stage_time_ms,
                    nationality_id=nationality,
                    using_wheel=using_wheel,
                    using_assists=using_assists,
                    ghost_data_b64=ghost_b64,
                    splits=tt_splits,
                    # Physics model of the run (orig/rev/epm) from the /lo/
                    # path prefix — None on vanilla traffic, which files under
                    # 'orig' on the web side.
                    physics=self._current_physics,
                )
                if ok:
                    print(f"[TT] PostTime accepted: vclass={vclass} track={track} "
                          f"time_ms={stage_time_ms} entry_id={entry_id}"
                          + (" (club stage — splits via StageComplete)"
                             if club_stage else ""))
                else:
                    print(f"[TT] PostTime: submit_time_trial returned False "
                          f"(vclass={vclass} track={track} time_ms={stage_time_ms})")
            except Exception as exc:
                print(f"[TT] submit_time_trial raised: {exc}")

        return {"ok": True, "Accepted": True, "EntryId": entry_id}

    def _stash_posttime_splits(self, vehicle_id: int,
                               splits: Optional[List[float]]) -> None:
        """Remember the PostTime's splits for the StageComplete that follows.

        Official/TT runs are proxied, so their stage_runs merge feed (httpd)
        is the only place those splits can land; entries expire after
        _POSTTIME_SPLITS_TTL_S (a quit between PostTime and StageComplete
        leaves nothing to hand over)."""
        now = time.time()
        with self._state_lock:
            stale = [vid for vid, (ts, _) in self._pending_posttime_splits.items()
                     if now - ts > _POSTTIME_SPLITS_TTL_S]
            for vid in stale:
                del self._pending_posttime_splits[vid]
            self._pending_posttime_splits[vehicle_id] = (now, splits)

    def take_posttime_splits(self, vehicle_id: int) -> Optional[List[float]]:
        """Pop the stashed PostTime splits for this car (None when absent or
        expired — a DNF close-out never had a PostTime to stash)."""
        with self._state_lock:
            entry = self._pending_posttime_splits.pop(vehicle_id, None)
        if entry is None:
            return None
        ts, splits = entry
        if time.time() - ts > _POSTTIME_SPLITS_TTL_S:
            return None
        return splits

    def _stash_posttime_distance(self, vehicle_id: int, distance_m: int) -> None:
        """Remember the PostTime run's measured distance (see
        _stash_posttime_splits) for the stage-detail merge that follows."""
        now = time.time()
        with self._state_lock:
            stale = [vid for vid, (ts, _) in self._pending_posttime_distance.items()
                     if now - ts > _POSTTIME_SPLITS_TTL_S]
            for vid in stale:
                del self._pending_posttime_distance[vid]
            self._pending_posttime_distance[vehicle_id] = (now, distance_m)

    def take_posttime_distance(self, vehicle_id: int) -> Optional[int]:
        """Pop the stashed PostTime run distance for this car (None when absent
        or expired)."""
        with self._state_lock:
            entry = self._pending_posttime_distance.pop(vehicle_id, None)
        if entry is None:
            return None
        ts, distance_m = entry
        if time.time() - ts > _POSTTIME_SPLITS_TTL_S:
            return None
        return distance_m

    def _stash_posttime_penalty(self, vehicle_id: int, penalty_ms: int) -> None:
        """Remember the PostTime run's detected penalties (see
        _stash_posttime_splits) for the stage-detail merge that follows."""
        now = time.time()
        with self._state_lock:
            stale = [vid for vid, (ts, _) in self._pending_posttime_penalty.items()
                     if now - ts > _POSTTIME_SPLITS_TTL_S]
            for vid in stale:
                del self._pending_posttime_penalty[vid]
            self._pending_posttime_penalty[vehicle_id] = (now, penalty_ms)

    def take_posttime_penalty(self, vehicle_id: int) -> Optional[int]:
        """Pop the stashed PostTime run penalties for this car (None when
        absent, expired, or no penalty was detected)."""
        with self._state_lock:
            entry = self._pending_posttime_penalty.pop(vehicle_id, None)
        if entry is None:
            return None
        ts, penalty_ms = entry
        if time.time() - ts > _POSTTIME_SPLITS_TTL_S:
            return None
        return penalty_ms

    def record_proxied_time_trial(self, params: Dict[str, Any]) -> None:
        """Listen-in recording of a TimeTrial.PostTime that is ALSO proxied to
        EGO (default mode): the game keeps talking to the real upstream board,
        while our site records the driver's personal best locally via
        _post_time's web call. Fire-and-forget in a daemon thread so a slow or
        failed web call can never affect the proxied request the game is
        waiting on."""
        def _run() -> None:
            try:
                self._post_time(params)
            except Exception as exc:  # stats must never break the proxy path
                print(f"[TT] record_proxied_time_trial failed: {exc}")
        Thread(target=_run, name="dr3-tt-record", daemon=True).start()

    @staticmethod
    def _status(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream returns empty body with X-EgoNet-Result=1
        return {"ok": True, "result_code": "1"}

    @staticmethod
    def _advertising_enabled(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real field name: IsEnabled (not Enabled)
        return {"ok": True, "IsEnabled": False}

    @staticmethod
    def _vanity_flags(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real field name: VanityFlags (not Flags)
        return {"ok": True, "VanityFlags": 0}

    @staticmethod
    def _staff(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream has detailed staff structure
        # Use template if available, otherwise return minimal valid structure
        template = _load_template("Staff.GetStaff")
        if template:
            return template  # type: ignore[return-value]
        return {
            "ok": True,
            "ChiefEngineer": {
                "ChiefEngineerId": 1,
                "ResearchLevel": 1,
                "DiagnosticLevel": 1,
                "ResearchUpCost": 100000,
                "DiagUpCost": 100000,
            },
            "Engineers": [
                {
                    "EngineerId": 1,
                    "EngineLevel": 1,
                    "ChassisLevel": 1,
                    "DrivetrainLevel": 1,
                    "RepairLevelFwd": 1,
                    "RepairLevelRwd": 1,
                    "RepairLevel4wd": 1,
                    "EngineUpCost": 100000,
                    "ChassisUpCost": 100000,
                    "DriveUpCost": 100000,
                    "RepairFwdUpCost": 100000,
                    "RepairRwdUpCost": 100000,
                    "Repair4wdUpCost": 100000,
                },
            ],
            "NextEngCost": 100000,
            "CoDriver": {
                "CoDriverId": 1,
                "WheelLevel": 1,
                "LogisticsLevel": 1,
                "RepairLevel": 1,
                "WheelUpCost": 100000,
                "LogisticsUpCost": 100000,
                "RepairUpCost": 100000,
            },
            "RxSpotter": 1,
        }

    def _inventory(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Return the player's inventory.

        When api_client is set, fetch the player's game profile from
        byagersi.com/rally and use real per-user currency/slot values.
        Falls back to a zero-balance stub when no api_client is configured
        or the profile fetch fails.
        """
        soft_currency = 0
        hard_currency = 0
        garage_slots = 8
        garage: Dict[str, Any] = {}

        if self.api_client is not None:
            try:
                profile = self.api_client.get_profile()
            except Exception as exc:
                print(f"[INVENTORY] api_client.get_profile() raised: {exc}")
                profile = None

            if profile:
                soft_currency = int(profile.get("soft_currency", 500000))
                hard_currency = int(profile.get("hard_currency", 0))
                garage_slots = int(profile.get("garage_slots", 8))
                garage = profile.get("garage") or {}
            else:
                # Profile fetch failed — give starter credits so the game is playable
                soft_currency = 500000

        return {
            "ok": True,
            "Inventory": {
                "SoftCurrency": soft_currency,
                "HardCurrency": hard_currency,
                "GarageSlots": 100,
                "Vehicles": self._all_vehicles(garage),
                "Upgrades": [],
                "Entitlements": [],
                "Liveries": [],
                "SeasonFlags": UInt32(15),
            },
        }

    @staticmethod
    def _all_vehicles(garage: Optional[Dict[str, Any]] = None) -> list:
        """Generate a full garage with every known vehicle, undamaged and ready.

        ``garage`` maps VehicleInstId (str) -> {tuning_id, livery_id} for the
        engine tuning / livery the player fitted, so a fitted setup persists
        across restarts instead of every vehicle reverting to TuningId/LiveryId
        0.  The instance id is the vehicle's ``Id`` field (idx + 1)."""
        garage = garage or {}
        # All vehicle IDs from the upstream inventory capture
        vehicle_ids = [
            382, 395, 396, 399, 400, 401, 468, 469, 470, 471,
            478, 480, 482, 483, 484, 485, 490, 502, 504, 511,
            513, 527, 529, 530, 531, 532, 533, 534, 535, 536,
            537, 538, 541, 543, 547, 548, 550, 554, 555, 556,
            557, 558, 559, 560, 561, 562, 563, 564, 565, 566,
            567, 569, 570, 571, 572, 573, 574, 575, 576, 577,
            578, 579, 580, 581, 582, 585, 586, 587, 588, 589,
            590, 593, 597, 600,
        ]
        vehicles = []
        for idx, vid in enumerate(vehicle_ids):
            inst_id = idx + 1
            fitted = garage.get(str(inst_id), {}) if garage else {}
            livery_id = int(fitted.get("livery_id", 0) or 0)
            tuning_id = int(fitted.get("tuning_id", 0) or 0)
            vehicles.append({
                "VehicleId": UInt32(vid),
                "LiveryId": UInt32(livery_id),
                "TuningId": UInt32(tuning_id),
                "UpgAvailable": 127,
                "UpgEnabled": 127,
                "TuningReady": 15,
                "TuningPurchased": 63,
                "IsNew": False,
                "IsRepairFree": True,
                "IsSellable": False,
                "Damage": {
                    "QuickRepairs": 0, "Bodywork": 0.0, "Brakes": 0.0,
                    "Gearbox": 0.0, "Differential": 0.0, "Wheels": 0.0,
                    "Engine": 0.0, "Radiator": 0.0, "Turbo": 0.0,
                    "Exhaust": 0.0, "Dampers": 0.0, "Clutch": 0.0,
                    "Springs": 0.0, "Lights": 0.0,
                },
                "CompDamage": {
                    "WheelsWear": UInt32(0), "Turbo": UInt32(0),
                    "Springs": UInt32(0), "Radiator": 0.0,
                    "Lights": 0.0, "Gearbox": UInt32(0),
                    "WheelsImpact": UInt32(0), "Exhaust": 0.0,
                    "DiffImpact": UInt32(0), "DiffWear": UInt32(0),
                    "Dampers": UInt32(0), "Clutch": 0.0,
                    "Brakes": UInt32(0), "Bodywork": UInt32(0),
                    "Engine": 0.0, "QuickRepairs": 0,
                },
                "SellPrice": 0,
                "ResearchTarget": UInt32(0),
                "ResearchPercent": 1.0,
                "IsLocked": False,
                "LockChallengeId": 0,
                "LockEntity": Int64(0),
                "LockReason": 0,
                "LockExpiry": Timestamp(0),
                "LockLocation": UInt32(0),
                "DistanceDriven": 0,
                "Podiums": 0,
                "EventsEntered": 0,
                "EventsFinished": 0,
                "Terminals": 0,
                "Id": Int64(inst_id),
            })
        return vehicles

    @staticmethod
    def _store(params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "Products": [],
            "RefreshSeconds": 3600,
            "CurrencyFilter": int(params.get("CurrencyFilter", 0) or 0),
        }

    @staticmethod
    def _rewards(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream returns just {"Rewards": []}
        return {"ok": True, "Rewards": []}

    # -- Repairs.* write actions ------------------------------------------
    # These are performed synchronously from the vehicle-prep UI and the
    # client validates the response body.  Shapes captured from real upstream
    # (159.153.126.42) on 2026-08-23:
    #   Repairs.SetLivery {VehicleInstId, LiveryId}      -> {"Result": 0}
    #   Repairs.FitTuning {VehicleInstId, EngineTuningId}-> {"Cost": N, "Result": 0}
    #   Repairs.PerformRepairs {per-part levels}         -> {"Result": 0,
    #        "Cost": N, "Damage": {..14 floats..},
    #        "CompDamage": {..16 fields..}, "NewSellPrice": N}
    # ``Cost`` is what the server charged; we return 0 so the community server
    # applies liveries/tuning/repairs for free (Result 0 is the success flag).

    def _repairs_set_livery(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # Persist the garage livery so GetInventory reflects it after a
        # restart.  VehicleInstId is the inventory instance id; the web side
        # ignores transient (<= 0) ids.
        inst = int(_val(params.get("VehicleInstId", 0)) or 0)
        livery = int(_val(params.get("LiveryId", 0)) or 0)
        if self.api_client is not None and inst > 0:
            try:
                self.api_client.set_garage(inst, livery_id=livery)
            except Exception as exc:
                print(f"[REPAIRS] SetLivery persist raised: {exc}")
        return {"ok": True, "Result": 0}

    def _repairs_fit_tuning(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # Persist the fitted engine tuning so GetInventory reflects it after a
        # restart.  EngineTuningId maps to the vehicle's inventory TuningId.
        inst = int(_val(params.get("VehicleInstId", 0)) or 0)
        tuning = int(_val(params.get("EngineTuningId", 0)) or 0)
        if self.api_client is not None and inst > 0:
            try:
                self.api_client.set_garage(inst, tuning_id=tuning)
            except Exception as exc:
                print(f"[REPAIRS] FitTuning persist raised: {exc}")
        return {"ok": True, "Result": 0, "Cost": 0}

    def _repairs_perform(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # Return the vehicle fully repaired (all damage zeroed): the client
        # applies the returned Damage/CompDamage to the car.  Field layout
        # mirrors the per-vehicle blocks in _all_vehicles().
        damage = {
            "QuickRepairs": 0, "Bodywork": 0.0, "Brakes": 0.0,
            "Gearbox": 0.0, "Differential": 0.0, "Wheels": 0.0,
            "Engine": 0.0, "Radiator": 0.0, "Turbo": 0.0,
            "Exhaust": 0.0, "Dampers": 0.0, "Clutch": 0.0,
            "Springs": 0.0, "Lights": 0.0,
        }
        comp_damage = {
            "WheelsWear": UInt32(0), "Turbo": UInt32(0),
            "Springs": UInt32(0), "Radiator": 0.0,
            "Lights": 0.0, "Gearbox": UInt32(0),
            "WheelsImpact": UInt32(0), "Exhaust": 0.0,
            "DiffImpact": UInt32(0), "DiffWear": UInt32(0),
            "Dampers": UInt32(0), "Clutch": 0.0,
            "Brakes": UInt32(0), "Bodywork": UInt32(0),
            "Engine": 0.0, "QuickRepairs": 0,
        }
        return {
            "ok": True,
            "Result": 0,
            "Cost": 0,
            "Damage": damage,
            "CompDamage": comp_damage,
            "NewSellPrice": 0,
        }

    def _repairs_apply_damage(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # The game syncs a vehicle instance's damage state (VehicleInstId +
        # CompDamage) when the garage shows a damaged car. Real upstream answers
        # with an EMPTY vdic and does nothing else (Saved Captures/
        # Repairs.ApplyDamage.json), so mirror that exactly. Must NOT be routed
        # through _repairs_set_livery: that handler would read the absent
        # LiveryId as 0 and reset the car's persisted garage livery on every call.
        # The damage shown on the website comes from StageComplete.CompDamage.
        return {"ok": True}

    def _get_challenges(self, params: Dict[str, Any]) -> Union[Dict[str, Any], bytes]:
        """Serve the Events page (RaceNetChallenges.GetChallenges).

        Real RaceNet returned the official daily/weekly/monthly challenges
        here — separate from club championships, which live in Clubs.GetClubs.
        We build the same shape from the web API's active non-club events.

        Without an api_client (local-only mode) fall back to the captured
        upstream template: its entry windows have long expired so the game
        shows an empty Events page, but the payload is structurally valid —
        the exact behaviour this handler had before officials were wired up.
        """
        if self.api_client is None:
            template = _load_template("RaceNetChallenges.GetChallenges")
            if template:
                return template
            return {"ok": True, "Challenges": [], "Progress": []}

        challenges, web_events = self._official_challenges_from_api()
        return {
            "ok": True,
            "Challenges": challenges,
            "Progress": self._build_user_progress(web_events),
        }

    def _official_challenges_from_api(
        self,
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Convert active official (non-club) web events to EgoNet Challenges.

        Returns ``(challenges_egonet, web_events_served)``. Populates
        ``_challenge_event_map`` for each served challenge so StageBegin /
        StageComplete / leaderboard lookups can route back to the web event.

        Fixed field values (ClubId=0, ChallengeType=1, ScoringType=0, Mode=0,
        UseInvVehicle=True, the lng_* display names, the Category tab ids and
        the 10-minute EntryWindow submit grace) all mirror the real upstream
        GetChallenges capture in data/upstream_templates/.
        """
        assert self.api_client is not None
        try:
            web_events = self.api_client.get_challenges()
        except Exception as exc:
            print(f"[CHALLENGES] api_client.get_challenges() raised: {exc}")
            return [], []

        challenges_egonet: List[Dict[str, Any]] = []
        served: List[Dict[str, Any]] = []
        for idx, wevt in enumerate(web_events):
            wevt_id = wevt.get("id", f"official-{idx}")
            chal_id = _stable_int_id(wevt_id, base=400000)

            car_class_label: str = wevt.get("car_class", "")
            vclass_id = self.api_client.resolve_vclass_id(car_class_label)
            # Same rule as clubs: an unmappable class would produce an invalid
            # Requirement, which crashes the game — skip rather than guess.
            if vclass_id is None or vclass_id not in CONFIRMED_VEHICLE_CLASS_IDS:
                print(f"[CHALLENGES] Unmappable car class '{car_class_label}' "
                      f"for official event {wevt_id} — skipping")
                continue

            events_out = self._build_events_for_champ(wevt, chal_id)
            if not events_out:
                print(f"[CHALLENGES] No resolvable events for {wevt_id} — skipping")
                continue

            self._challenge_event_map[chal_id] = wevt_id

            window = self._window_for(wevt)
            # Upstream officials keep submissions open 600s past LastEntry
            # (End = LastEntry + 600 on every challenge in the capture).
            window.end = window.last_entry + 600

            etype = str(wevt.get("type", "") or "")
            settings = wevt.get("settings") or {}
            challenges_egonet.append(Challenge(
                name=_OFFICIAL_NAME_KEYS.get(etype, wevt.get("name", "Community Challenge")),
                challenge_type=1,
                scoring_type=0,
                challenge_id=chal_id,
                club_id=0,
                requirements=[{"Type": 1, "Value": UInt32(vclass_id)}],
                events=events_out,
                entry_window=window,
                num_entrants=len(wevt.get("entries", [])) if "entries" in wevt else 0,
                leaderboard_id=chal_id + 800000,
                is_hardcore=bool(settings.get("hardcore_damage", True)),
                exterior_cams=not bool(settings.get("force_cockpit_camera", False)),
                allow_assists=bool(settings.get("allow_assists", True)),
                unxpectd_moments=bool(settings.get("unexpected_moments", True)),
                category=_OFFICIAL_CATEGORY.get(etype, _OFFICIAL_CATEGORY_SPECIAL),
                mode=0,
                use_inv_vehicle=True,
                max_event_credits=_OFFICIAL_MAX_CREDITS.get(
                    etype, Challenge().max_event_credits),
            ).to_egonet())
            served.append(wevt)

        return challenges_egonet, served

    def _resolve_event_id(self, challenge_id: int, label: str) -> Optional[str]:
        """Map a numeric challenge_id back to a web event_id.

        ``_challenge_event_map`` is in-memory only and gets reset when the
        server restarts. If the game has a cached challenge_id from before
        the restart, we won't find it on the first request — repopulate the
        map by re-fetching the clubs list, then try again.

        If the challenge_id still isn't found, return None instead of
        falling back to a random event. Writing a stage submission to the
        wrong event id silently corrupts that event's leaderboard and the
        Progress/Tuning state for the actual event the player was in.
        """
        if self.api_client is None:
            return None
        event_id = self._challenge_event_map.get(challenge_id)
        if event_id:
            return event_id
        print(f"[STAGE] {label} unknown challenge_id={challenge_id} "
              f"(map has {len(self._challenge_event_map)} entries); "
              f"refreshing from clubs + challenges APIs")
        try:
            self._clubs_from_api()
        except Exception as exc:
            print(f"[STAGE] {label} clubs refresh raised: {exc}")
        # Official (Events page) challenges live in a different feed — refresh
        # it too so a game-cached official challenge_id survives a restart.
        self._official_challenges_from_api()
        event_id = self._challenge_event_map.get(challenge_id)
        if event_id:
            print(f"[STAGE] {label} resolved after refresh: event_id={event_id}")
            return event_id
        print(f"[STAGE] {label} challenge_id={challenge_id} not in any known "
              f"event after refresh; refusing to misroute submission")
        return None

    def get_streaming_state(self) -> Dict[str, Any]:
        """Read-only snapshot consumed by the OBS/SimHub text-file writer
        (see dr2server/streaming.py)."""
        return {
            "event_id": self._current_event_id,
            "club_id": self._current_club_id,
            "vehicle_id": self._current_vehicle_id,
            # Championship-wide stage progress (flat ordinal across all
            # sub-events); None/0 until the first StageBegin is seen.
            "stage_ordinal": self._current_stage_ordinal,
            "total_stages": self._current_total_stages,
            "stage_name": self._current_stage_name,
            # Direct labels from DataMining.DataEvent — these are what make
            # official dailies and time trials show up in the overlay files.
            "location": self._current_location_name,
            "car_class": self._current_car_class_label,
            "clubs_snapshot": self._clubs_snapshot,
        }

    def clear_streaming_context(self, reason: str) -> None:
        """Drop the streaming overlay's current event/club/stage context.

        Called when a championship ends for this player (final stage complete,
        season leg finished, DNF close-out) or when they abort — so the
        OBS/SimHub files go blank instead of holding the finished event's
        values until the next race overwrites them. The StreamingWriter
        detects the event_id set->None transition and clears the files itself;
        this only resets the dispatcher-side state."""
        self._current_event_id = None
        self._current_club_id = None
        self._current_vehicle_id = None
        self._current_stage_ordinal = None
        self._current_total_stages = 0
        self._current_stage_name = None
        self._current_location_name = None
        self._current_car_class_label = None
        print(f"[STREAM] dispatcher: streaming context cleared ({reason})")

    @staticmethod
    def _datamining_int(value: Any) -> int:
        try:
            if value is None or value == "":
                return 0
            return int(value)
        except (TypeError, ValueError):
            return 0

    def feed_datamining_event(self, payload: Dict[str, Any]) -> None:
        """Feed a DataMining.DataEvent body into the stage-detail buffer.

        Web /lo/ channel twin of httpd._log_datamining_event: the LO DLL
        forwards club-stage StageEnded snapshots straight to us (the player's
        local server never sees them), so without this feed direct /lo/ players
        would get no stage_runs rows at all. Only StageEnded matters — every
        other event name is ignored, and the ACK still goes out from
        dispatch() either way.
        """
        if self.stage_detail is None:
            return
        try:
            data = payload.get("Statistics", {}).get("Data", {})
            keys = data.get("keys")
            values = data.get("values")
            if str(data.get("event", "")) != "StageEnded" \
                    or not isinstance(keys, list) or not isinstance(values, list):
                return
            # The EgoNet decode wraps ints in typed objects (UInt32 etc.) —
            # unwrap them before the buffer's int coercion sees them.
            flat = {k: getattr(v, "value", v) for k, v in zip(keys, values)}
            self.stage_detail.feed_datamining(flat)
        except Exception as exc:  # never let detail recording break the request path
            print(f"[LO] stage-detail feed failed: {exc}")

    def note_datamining_event(self, event: str, fields: Dict[str, Any]) -> None:
        """Feed the streaming overlay with race context from DataMining events.

        Club races already get their labels from the club/event snapshot, but
        official dailies and time trials are proxied upstream and have no such
        entry. The game's own telemetry events carry the same ids for every
        race type, so use them as a direct fallback for car / class / location /
        stage name.
        """
        if event not in {"DriveStarted", "StageStarted", "StageEnded"}:
            return

        # Club stages are served locally and carry ChallengeType 2. Any other
        # type (official dailies, time trials, free play) has no club/event
        # snapshot entry — drop the stale club context so the overlay does not
        # keep showing the previous club's leaderboard / progress.
        if event in {"StageStarted", "StageEnded"} and "challenge_type" in fields:
            if self._datamining_int(fields.get("challenge_type")) != 2:
                self._current_event_id = None
                self._current_club_id = None
                stage_index = self._datamining_int(fields.get("stage_index"))
                stage_count = self._datamining_int(fields.get("stage_count"))
                self._current_stage_ordinal = stage_index
                self._current_total_stages = stage_count

        # Club races: the DataMining payload carries the same numeric
        # challenge id _challenge_event_map is keyed on, so stamp the club
        # context from it — Current Club.txt then appears as early as
        # Location.txt even when StartChallenge never resolved (cold start,
        # stale game-cached id). Local map lookup only: this runs on the
        # proxy path and must never trigger a web fetch.
        if self._datamining_int(fields.get("challenge_type")) == 2:
            cid = self._datamining_int(fields.get("challenge_id"))
            event_id = self._challenge_event_map.get(cid) if cid else None
            if event_id and event_id != self._current_event_id:
                self._current_event_id = event_id
                for evt in self._clubs_snapshot.get("events", []) or []:
                    if evt.get("id") == event_id:
                        club_id = evt.get("club_id")
                        if club_id:
                            self._current_club_id = club_id
                        break
                if self.verbose_logging:
                    print(f"[STREAM] dispatcher: datamining {event} set "
                          f"event_id={event_id!r} "
                          f"club_id={self._current_club_id!r}")

        vehicle_id = self._datamining_int(fields.get("vehicle_id"))
        if vehicle_id:
            self._current_vehicle_id = vehicle_id

        class_id = self._datamining_int(fields.get("vehicle_class_id"))
        if class_id:
            try:
                self._current_car_class_label = VehicleClass(class_id).label
            except ValueError:
                pass

        location_name: Optional[str] = None
        stage_name: Optional[str] = None
        track_model_id = self._datamining_int(fields.get("track_model_id"))
        if track_model_id:
            try:
                track = Track(track_model_id)
                stage_name = track.display_name
                location_name = track.location.display_name
            except ValueError:
                pass

        if not location_name:
            location_id = self._datamining_int(fields.get("location_id"))
            if location_id:
                try:
                    location_name = Location(location_id).display_name
                except ValueError:
                    pass

        if location_name:
            self._current_location_name = location_name
        if stage_name:
            self._current_stage_name = stage_name

        if self.verbose_logging:
            print(
                f"[STREAM] dispatcher: datamining {event} set "
                f"vehicle_id={self._current_vehicle_id!r} "
                f"class={self._current_car_class_label!r} "
                f"location={self._current_location_name!r} "
                f"stage={self._current_stage_name!r}"
            )

    def _champ_layout(self, event_id: str) -> List[int]:
        """Stage counts per sub-event for a championship; [] if unknown.

        For legacy / single-event events this is ``[len(stages)]``, so callers
        that sum it get the same number the old single-event path produced.
        """
        if self.api_client is None or not event_id:
            return []
        try:
            evt = self.api_client.get_event(event_id)
        except Exception as exc:
            print(f"[STAGE] get_event({event_id}) raised: {exc}")
            return []
        if not evt:
            return []
        evs = evt.get("events")
        if evs:
            return [len(ev.get("stages", []) or []) for ev in evs]
        return [len(evt.get("stages", []) or [])]

    def _event_mode(self, event_id: str) -> str:
        """Championship mode ('multi'/'season') for an event id.

        Reads the cached clubs snapshot first (no network); falls back to a
        web-API fetch. Unknown/legacy events default to 'multi', matching
        normalize_championship on the web side."""
        if event_id and self._clubs_snapshot:
            for evt in self._clubs_snapshot.get("events", []) or []:
                if evt.get("id") == event_id:
                    mode = evt.get("mode")
                    return mode if mode in ("multi", "season") else "multi"
        if event_id and self.api_client is not None:
            try:
                evt = self.api_client.get_event(event_id) or {}
            except Exception as exc:
                print(f"[STAGE] get_event({event_id}) for mode raised: {exc}")
                return "multi"
            mode = (evt.get("settings") or {}).get("mode")
            return mode if mode in ("multi", "season") else "multi"
        return "multi"

    def _stage_offset(self, event_id: str, event_index: int) -> int:
        """Flat-ordinal offset for the first stage of sub-event ``event_index``.

        Zero for event_index 0 (no fetch), so the single-event path is
        unchanged; otherwise the sum of earlier sub-events' stage counts.
        """
        if event_index <= 0:
            return 0
        return sum(self._champ_layout(event_id)[:event_index])

    def _stage_track_id(self, event_id: str, sub_index: int,
                        stage_index: int) -> Optional[int]:
        """Track id of one leg's stage within a web event (None if unresolvable)."""
        if self.api_client is None or not event_id:
            return None
        try:
            ev = self.api_client.get_event(event_id)
        except Exception:
            return None
        legs = self._events_of(ev or {})
        if not 0 <= sub_index < len(legs):
            return None
        stages = (legs[sub_index] or {}).get("stages") or []
        if not 0 <= stage_index < len(stages):
            return None
        try:
            return int((stages[stage_index] or {}).get("track_id"))
        except (TypeError, ValueError):
            return None

    def _stage_limit_for_flat(self, event_id: str, flat: int) -> int:
        """The game's per-stage time limit (the item-8 DNF cap) for one FLAT
        stage ordinal of a web event, in ms. 0 when unresolvable: mod routes
        have no CSV row, unknown track ids do not, and a rallycross stage
        without a lap count cannot be capped (stage_limits semantics)."""
        if self.api_client is None or not event_id or flat < 0:
            return 0
        try:
            ev = self.api_client.get_event(event_id)
        except Exception:
            return 0
        if not ev:
            return 0
        offset = 0
        for leg in self._events_of(ev):
            stages = leg.get("stages") or []
            n = len(stages)
            if flat < offset + n:
                ws = stages[flat - offset] or {}
                try:
                    tid = int(ws.get("track_id") or 0)
                except (TypeError, ValueError):
                    tid = 0
                if not tid:
                    return 0
                laps: Optional[int] = None
                try:
                    if self._leg_is_rx(ev, leg):
                        raw_laps = leg.get("rx_laps")
                        plan = rallycross_stage_plan(
                            n, laps=max(1, int(raw_laps))
                            if raw_laps is not None else None)
                        laps = plan[flat - offset][1] \
                            if flat - offset < len(plan) else None
                except (TypeError, ValueError):
                    laps = None
                return stage_limit_ms(tid, laps=laps)
            offset += n
        return 0

    def _club_stage_open_on(self, track_id: int) -> bool:
        """True when a club stage on this track has been begun but not yet
        completed — its PostTime's splits must not claim the UDP run (the club
        StageComplete path owns it), though the best + ghost are still filed."""
        if not track_id:
            return False
        with self._state_lock:
            open_tracks = list(self._open_club_stages.values())
        return any(t == track_id for t in open_tracks)

    def note_official_stage_begin(self, payload: Dict[str, Any]) -> None:
        """Arm the telemetry run clock on a proxied (official) stage begin, so
        the PostTime that follows claims the UDP run just driven — never an
        older one (e.g. from a DNF'd earlier stage).

        Also records the car for the streaming overlay: official stages are
        proxied, so the local `_stage_begin` handler never sees them.
        """
        self._telemetry_arm_wall = time.time()
        raw_vehicle_id = _val(payload.get("VehicleId"))
        try:
            vehicle_id = int(raw_vehicle_id) if raw_vehicle_id not in (None, "") else 0
        except (TypeError, ValueError):
            vehicle_id = 0
        if vehicle_id:
            self._current_vehicle_id = vehicle_id

    def _subevent_range(self, event_id: str, event_index: int,
                        layout: Optional[List[int]] = None) -> tuple[int, Optional[int]]:
        """``(offset, count)`` flat-ordinal range of sub-event ``event_index``;
        count is None when the layout is unknown. Pass ``layout`` when the
        caller already fetched it so a request doesn't hit the web twice."""
        if layout is None:
            layout = self._champ_layout(event_id)
        if not layout or event_index < 0 or event_index >= len(layout):
            return 0, None
        return sum(layout[:event_index]), layout[event_index]

    @staticmethod
    def _time_in_range(completed_stages: List[Dict[str, Any]],
                       offset: int, count: Optional[int]) -> int:
        """Sum of completed-stage times whose flat ``stage_index`` falls in
        this rally's range. Each rally is its own challenge, so its
        ChampTimeMs must not carry earlier rallies' times."""
        total = 0
        for s in completed_stages:
            idx = int(s.get("stage_index", 0) or 0)
            if idx < offset or (count is not None and idx >= offset + count):
                continue
            total += int(s.get("time_ms", 0) or 0)
        return total

    def _total_stages_for_event(self, event_id: str) -> int:
        """Total configured stage count across ALL sub-events (championship
        total). 0 if unknown; equals the stage count for single-event events."""
        return sum(self._champ_layout(event_id))

    def _stage_progress_info(self, event_id: Optional[str], sub_index: int,
                             stage_index: int) -> tuple[Optional[str], int, int]:
        """(stage name, current leg's stage count, championship-wide total).

        Reads the cached clubs snapshot first (no network); falls back to a
        web-API event fetch. Unknown values come back as None/0 — callers keep
        their previous state rather than blanking it."""
        legs: List[Dict[str, Any]] = []
        if event_id and self._clubs_snapshot:
            for evt in self._clubs_snapshot.get("events", []) or []:
                if evt.get("id") == event_id:
                    legs = evt.get("events") or []
                    break
        if not legs and event_id and self.api_client is not None:
            try:
                evt = self.api_client.get_event(event_id) or {}
                legs = evt.get("events") or []
            except Exception as exc:
                print(f"[STAGE] get_event({event_id}) for stage progress raised: {exc}")
        if not legs:
            return None, 0, 0
        counts = [len(ev.get("stages") or []) for ev in legs]
        name: Optional[str] = None
        if sub_index < len(legs):
            stages = legs[sub_index].get("stages") or []
            if stage_index < len(stages):
                n = stages[stage_index].get("name")
                name = str(n) if n else None
        return name, (counts[sub_index] if sub_index < len(counts) else 0), sum(counts)

    def event_stage_progress(self, event_id: Optional[str]) -> Optional[tuple[int, int]]:
        """Authoritative ``(total_stages, current_1based)`` for an event from the
        web API. ``total`` sums every leg's stages (so multi-location rallies
        report the full championship length); ``current`` is the player's resume
        position — the first flat stage index they have not yet completed, +1,
        clamped to ``total`` (a fresh event is 1; a finished one is ``total``).
        Returns None when the event or its total can't be resolved. Called by the
        streaming writer thread only — never on the RPC path."""
        if not event_id or self.api_client is None:
            return None
        try:
            ev = self.api_client.get_event(event_id) or {}
        except Exception as exc:
            print(f"[STREAM] get_event({event_id}) for stage progress raised: {exc}")
            return None
        legs = ev.get("events") or []
        if legs:
            total = sum(len(leg.get("stages") or []) for leg in legs)
        else:
            total = len(ev.get("stages") or [])
        if total <= 0:
            return None

        current = 1
        try:
            prog = self.api_client.get_my_progress() or {}
        except Exception as exc:
            print(f"[STREAM] get_my_progress for stage progress raised: {exc}")
            prog = {}
        entry = next(
            (e for e in (prog.get("events") or []) if e.get("event_id") == event_id),
            None,
        )
        if entry:
            done = set()
            for s in entry.get("completed_stages") or []:
                try:
                    idx = int(s.get("stage_index"))
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < total:
                    done.add(idx)
            i = 0
            while i < total and i in done:
                i += 1
            current = min(i + 1, total)
        return total, current

    def _stage_begin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        import base64
        req = StageBeginRequest.from_egonet(params)
        print(f"[STAGE] Begin: challenge={req.challenge_id} event={req.event_index} "
              f"stage={req.stage_index} vehicle={req.vehicle_id} livery={req.livery_id} "
              f"tyres={req.tyres_remaining} compound={req.tyre_compound}")

        event_id = self._resolve_event_id(req.challenge_id, "Begin")
        # Per-leg / single-event challenges: the game always reports
        # event_index=0 (each championship leg is a separate challenge), so the
        # real sub-event comes from the challenge_id map.  A #39 single-challenge
        # id is absent from that map, and the game addresses its legs with
        # EventIndex = leg index — the fallback below picks that up directly.
        sub_index = self._challenge_subevent_map.get(req.challenge_id, req.event_index)
        # Flat championship-wide stage ordinal; == stage_index for event 0.
        gidx = req.stage_index + (self._stage_offset(event_id, sub_index) if event_id else 0)

        # Remember where the player is: a terminal-damage close-out arrives at
        # the END of the leg, so this is the only in-session record of which
        # stage they were actually on (see _dnf_skip_plan).  Keyed by leg too —
        # a #39 single-challenge id serves every leg under one challenge_id.
        self._last_begin_stage[(req.challenge_id, sub_index)] = req.stage_index

        # Mark this stage as in-progress on its track so the PostTime the game
        # fires at the finish is recognized as a club-stage time, not a TT (#49).
        if event_id:
            self._open_club_stages[(req.challenge_id, sub_index, req.stage_index)] = (
                self._stage_track_id(event_id, sub_index, req.stage_index) or 0)

        # Arm the telemetry run clock: the UDP trajectory for this stage starts
        # now, so on the clean StageComplete we claim the completed run started
        # after this wall-clock (never an older one).
        self._telemetry_arm_wall = time.time()

        if event_id:
            self._current_event_id = event_id
        if req.vehicle_id:
            self._current_vehicle_id = req.vehicle_id
        if event_id and self._clubs_snapshot:
            for evt in self._clubs_snapshot.get("events", []) or []:
                if evt.get("id") == event_id:
                    self._current_club_id = evt.get("club_id") or self._current_club_id
                    break
        # Championship-wide stage progress for the streaming overlay.
        if event_id:
            self._current_stage_ordinal = gidx
            sname, _leg_n, total = self._stage_progress_info(
                event_id, sub_index, req.stage_index)
            if sname is not None:
                self._current_stage_name = sname
            if total:
                self._current_total_stages = total
        if self.verbose_logging:
            print(f"[STREAM] dispatcher: stage_begin set "
                  f"event_id={self._current_event_id!r} "
                  f"club_id={self._current_club_id!r} "
                  f"vehicle_id={self._current_vehicle_id!r} "
                  f"stage={gidx + 1}/{self._current_total_stages} "
                  f"name={self._current_stage_name!r}")

        # Persist the pre-stage setup so my-progress reflects it for later calls.
        if event_id and self.api_client is not None:
            tuning_b64 = base64.b64encode(req.tuning_setup).decode("ascii") if req.tuning_setup else ""
            spare_tyres = None
            if req.tuning_setup:
                from .tuning import TuningBlob
                blob = TuningBlob.decode(req.tuning_setup)
                if blob is not None:
                    spare_tyres = blob.spare_tyres()
            try:
                self.api_client.submit_stage_begin(
                    event_id=event_id,
                    stage_index=req.stage_index,
                    event_index=sub_index,
                    vehicle_id=req.vehicle_id if req.vehicle_id else None,
                    livery_id=req.livery_id,
                    tuning_setup_b64=tuning_b64,
                    tyre_compound=req.tyre_compound,
                    tyres_remaining=req.tyres_remaining,
                    nationality_id=req.nationality_id,
                    spare_tyres=spare_tyres,
                    physics=self._current_physics,
                )
            except Exception as exc:
                print(f"[STAGE] Begin api_client.submit_stage_begin() raised: {exc}")

        # Build the Progress block that will be relayed back to the client.
        # The client uses this as the source of truth for the stage-start UI,
        # so values must reflect the persisted state of prior completed stages
        # (damage, ChampTimeMs) and echo the request for this stage's setup
        # (Vehicle/Livery/Tyres/Tuning).
        ep = self._user_progress_for_event(event_id) if event_id else None
        completed_stages = (ep or {}).get("completed_stages", []) if ep else []
        # Earlier stages' state for the stage-start UI. In non-multi modes only
        # THIS rally's stages count: each rally is its own challenge, so its
        # damage starts from zero. Multi mode sums championship-wide below.
        rally_offset = gidx - req.stage_index
        prior_completed = [
            s for s in completed_stages
            if rally_offset <= int(s.get("stage_index", 0) or 0) < gidx
        ]
        # Multi-Location Rally carries the car's damage championship-wide (the
        # wear keeps accumulating across locations), so a new location resumes
        # with the previous one's final damage instead of a fresh car; other
        # modes start each rally from zero. Mirrors the champ_time_ms split.
        if self._event_mode(event_id) == "multi":
            dmg_prior = [
                s for s in completed_stages
                if int(s.get("stage_index", 0) or 0) < gidx
            ]
        else:
            dmg_prior = prior_completed
        last_prior = dmg_prior[-1] if dmg_prior else None

        # A StageBegin for an already-finished event is a restart attempt
        # (backlog 19): report zero remaining attempts so the client has no
        # re-entry into completed club legs.
        _layout = self._champ_layout(event_id) if event_id else []
        if self._per_subevent(req.challenge_id):
            _ev_count = _layout[sub_index] if 0 <= sub_index < len(_layout) else 0
        else:
            _ev_count = sum(_layout)
        # Range count (see _done_in_range): a prefix count would read an
        # already-finished leg as unstarted for mid-season season joiners.
        done_in_event = self._done_in_range(
            completed_stages, rally_offset, _ev_count)
        event_complete = _ev_count > 0 and done_in_event >= _ev_count

        if last_prior is not None:
            vehicle_damage = self._damage_from_dict(last_prior.get("vehicle_damage"))
        else:
            vehicle_damage = self._damage_from_dict(None)  # all zeros
        # Multi-Location Rally shows the running championship total on every
        # leg (backlog 38); other modes keep per-rally timers.
        if self._event_mode(event_id) == "multi":
            champ_time_ms = sum(
                int(s.get("time_ms", 0) or 0) for s in completed_stages
                if int(s.get("stage_index", 0) or 0) < gidx
            )
        else:
            champ_time_ms = sum(int(s.get("time_ms", 0) or 0) for s in prior_completed)

        progress = self._build_progress_dict(
            challenge_id=req.challenge_id,
            target_stage_index=req.stage_index,
            state=1,  # 1 = stage active/in-progress
            vehicle_id=req.vehicle_id or 0,
            livery_id=req.livery_id or 0,
            meters_driven=0,  # fresh stage start
            champ_time_ms=champ_time_ms,
            has_repaired=False,
            repair_penalty_ms=0,
            vehicle_damage=vehicle_damage,
            tyre_compound=req.tyre_compound,
            tyres_remaining=req.tyres_remaining,
            tuning_bytes=req.tuning_setup or self._decode_tuning_b64(""),
            attempts_left=self._attempts_left_for(ep, completed=event_complete),
            # A #39 single-challenge id addresses its legs by EventIndex; echo
            # the leg back so the client's event screen stays on it.  Per-leg
            # challenges serve a one-event list and always keep index 0.
            event_index=(sub_index if req.challenge_id in self._multi_event_challenges
                         else 0),
        )

        return {"ok": True, "Progress": progress, "ResultCode": 0}

    def _dnf_skip_plan(self, event_id: str, sub_index: int,
                       closeout_stage: int,
                       race_status: int,
                       challenge_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Terminal-damage skip plan (backlog 32, step 3).

        The game's abandon flow advances to the END of the leg and closes out
        its LAST stage (n-1) with rs=5 regardless of where the player was —
        captured 2026-10-29 on a 6-stage season leg: retiring on stage 3 and
        retiring in the service park before any stage BOTH closed out stage 5.
        The closeout index therefore says nothing about the wrecked stage on
        legs longer than two (the old rs-based "wrecked = closeout-1" guess
        only coincided with the truth on 2-stage legs). The wrecked stage is
        resolved from stored data instead: after a wreck the game queries the
        leaderboard of the stage the player was ON with PlayerBest set to that
        stage's exact time limit, and our pre-persist stores it — so an
        unflagged entry whose stored time equals its limit (genuine finishes
        are always strictly below their limit; DNF-flagged entries carry
        race_status != 0) identifies the wrecked stage. The most recent
        StageBegin of this session is the fallback when no such signature
        exists (e.g. a service-park retirement with no pre-persist).

        The player resumes at the next service area: a stage's ``service_area``
        label describes the service BEFORE that stage (the builder's per-stage
        column), so that is the first stage after the wreck whose label is
        non-None. When none exists in the current leg, the mode decides:
        Multi-Location Rally legs form ONE continuous rally across locations —
        a service exists only where it is labelled, so the start of the
        following leg is NOT automatically one; the later legs are scanned for
        the first stage that carries a service, everything from the wreck up to
        it (whole intervening legs included) is marked DNF, and when no later
        stage carries a service at all the championship ends here (every
        remaining stage of every remaining leg is marked DNF). Rally Season
        legs are separate rallies each starting from their own service park, so
        only the rest of the current leg is skipped. Every skipped stage is
        marked DNF at its max time (the per-stage limit table in
        ``stage_limits``). Returns one ``{"stage_index", "time_ms"}`` entry per
        skipped stage (local indices within the entry's leg; entries targeting
        another leg carry their own ``event_index``); empty when the leg can't
        be resolved, in which case the web side falls back to the legacy
        single-marker behavior.
        """
        try:
            ev = self.api_client.get_event(event_id) if self.api_client else None
        except Exception:
            return []
        legs = self._events_of(ev or {})
        if not 0 <= sub_index < len(legs):
            return []
        leg = legs[sub_index] or {}
        stages = leg.get("stages") or []
        n = len(stages)
        if n == 0:
            return []
        def _leg_rx_and_laps(leg_i: Dict[str, Any]) -> tuple[bool, List[int]]:
            st = leg_i.get("stages") or []
            try:
                rx = self._leg_is_rx(ev or {}, leg_i)
            except Exception:
                rx = False
            if not rx:
                return False, []
            raw_laps = leg_i.get("rx_laps")
            try:
                rx_laps = max(1, int(raw_laps)) if raw_laps is not None else None
            except (TypeError, ValueError):
                rx_laps = None
            return True, [p[1] for p in rallycross_stage_plan(len(st), laps=rx_laps)]

        def _stage_limit(leg_i: Dict[str, Any], i: int,
                         laps_plan_i: List[int]) -> int:
            ws = (leg_i.get("stages") or [None])[i] or {}
            tid = ws.get("track_id")
            try:
                tid = int(tid) if tid is not None else 0
            except (TypeError, ValueError):
                tid = 0
            laps = laps_plan_i[i] if i < len(laps_plan_i) else None
            return stage_limit_ms(tid, laps=laps)

        def _stage_service(leg_i: Dict[str, Any], j: int, rx: bool) -> bool:
            ws = (leg_i.get("stages") or [None])[j] or {}
            if rx:
                return True
            label = ws.get("service_area")
            # "None" is the no-service label; JSON null means legacy/unset and
            # falls back to parity (same rule as the served stage build).
            return (service_area_for_level(label)[0]
                    if label is not None else (j % 2 == 0))

        is_rx, laps_plan = _leg_rx_and_laps(leg)

        def _limit_ms(i: int) -> int:
            return _stage_limit(leg, i, laps_plan)

        offset = sum(len(l.get("stages") or []) for l in legs[:sub_index])
        ep = (self._user_progress_for_event(event_id)
              if self.api_client else None)
        completed = (ep or {}).get("completed_stages", []) if ep else []
        cands: List[int] = []
        for s in completed:
            try:
                si = int(s.get("stage_index")) - offset
            except (TypeError, ValueError):
                continue
            if not 0 <= si < n:
                continue
            lim = _limit_ms(si)
            stored = int(s.get("time_ms", 0) or 0)
            rs = int(s.get("race_status", 0) or 0)
            if lim > 0 and stored == lim and not rs:
                cands.append(si)
        if cands:
            wrecked = max(cands)
        else:
            lb = (self._last_begin_stage.get((challenge_id, sub_index))
                  if challenge_id is not None else None)
            wrecked = lb if (lb is not None and 0 <= lb < n) else 0
        wrecked = max(0, min(wrecked, n - 1))
        # The service BEFORE stage j exists iff its label is non-None (RX legs
        # serve a service on every stage — see _apply_rallycross_stage_format),
        # so the next service after the wreck is the first such stage strictly
        # after it; resume there. No later stage in the leg carries one -> the
        # rest of the leg is skipped and (in multi mode) the later legs are
        # scanned too.
        resume = n
        for j in range(wrecked + 1, n):
            if _stage_service(leg, j, is_rx):
                resume = j
                break

        plan: List[Dict[str, Any]] = []

        def _add(leg_idx: int, i: int, leg_i: Dict[str, Any],
                 laps_plan_i: List[int]) -> None:
            entry: Dict[str, Any] = {
                "stage_index": i,
                "time_ms": _stage_limit(leg_i, i, laps_plan_i),
            }
            if leg_idx != sub_index:
                # Cross-leg entries carry their own leg index; the web side
                # defaults to the marker's leg when it is absent.
                entry["event_index"] = leg_idx
            plan.append(entry)

        if self._event_mode(event_id) == "multi" and resume == n:
            # Multi-Location Rally legs form ONE continuous rally across
            # locations — unlike Rally Seasons, where every rally starts from
            # its own service park. Scan the later legs for the first stage
            # that carries a service; everything from the wreck up to it (whole
            # intervening legs included) is skipped. When no later stage
            # carries a service at all, the championship ends here: every
            # remaining stage of every remaining leg is marked DNF, so nothing
            # is left to continue from.
            for i in range(wrecked, n):
                _add(sub_index, i, leg, laps_plan)
            for li in range(sub_index + 1, len(legs)):
                next_leg = legs[li] or {}
                rx_li, laps_li = _leg_rx_and_laps(next_leg)
                hit = None
                for j in range(len(next_leg.get("stages") or [])):
                    if _stage_service(next_leg, j, rx_li):
                        hit = j
                        break
                upper = hit if hit is not None else len(next_leg.get("stages") or [])
                for i in range(upper):
                    _add(li, i, next_leg, laps_li)
                if hit is not None:
                    break
        else:
            for i in range(wrecked, resume):
                plan.append({"stage_index": i, "time_ms": _limit_ms(i)})
        return plan

    def _stage_complete(self, params: Dict[str, Any]) -> Dict[str, Any]:
        import dataclasses
        req = StageCompleteRequest.from_egonet(params)
        print(f"[STAGE] Complete: challenge={req.challenge_id} event={req.event_index} "
              f"stage={req.stage_index} time={req.stage_time:.3f}s "
              f"distance={req.meters_driven}m status={req.race_status} "
              f"wheel={req.using_wheel} assists={req.using_assists}")

        event_id = self._resolve_event_id(req.challenge_id, "Complete")
        # Recover the real sub-event index.  Per-leg / single-event challenges:
        # the game always sends event_index=0, so it comes from the challenge_id
        # map; a #39 single-challenge id falls back to the request's EventIndex
        # (leg index), which is authoritative there.
        sub_index = self._challenge_subevent_map.get(req.challenge_id, req.event_index)

        # The stage is closed (clean or DNF close-out): clear its in-progress
        # mark so later PostTimes on this track are treated as time trials again.
        self._open_club_stages.pop(
            (req.challenge_id, sub_index, req.stage_index), None)

        # Convert the request payloads back to plain dicts for the API call.
        mud_dict = dataclasses.asdict(req.vehicle_mud)
        dmg_dict = dataclasses.asdict(req.comp_damage)
        _qr = getattr(req.comp_damage.quick_repairs, "value", req.comp_damage.quick_repairs)
        has_repaired = req.recov_to_service or _qr > 0
        time_ms = int(req.stage_time * 1000)

        # Persist only clean finishes. Two non-finish shapes close a stage
        # (backlog 32, step 2): race_status != 0 (club terminal-damage
        # close-out, rs=4) and recov_to_service=True (daily-shape close-out —
        # the game sends rs=0 with the stage's time limit as StageTime; the
        # real upstream answers that shape with State=6 DNF, so it must not be
        # recorded as a completion). For DNF shapes we send a marker instead:
        # the game pre-persisted the time-limit value via its post-wreck
        # leaderboard query, and the web side flags that entry (race_status)
        # without changing its time. Either way we still build a Progress
        # response below.
        finished_cleanly = req.race_status == 0 and not req.recov_to_service

        # Real per-segment splits from the UDP run just driven (None when
        # telemetry is off/unavailable or the stage's split count is unknown).
        # Computed once, BEFORE the detail merge feed, so both the merged row
        # and the club submission carry them regardless of half arrival order;
        # the flat ordinal correlates the row with results.stages_json. The
        # same run yields the penalties the game baked into the reported time
        # (in-run clock jumps + report-time service additions); those are
        # stored separately so scoring can add them back to the raw driving
        # time it submits.
        splits = None
        flat_index = None
        penalties_ms = 0
        if event_id and self.api_client is not None and finished_cleanly:
            runs = (self.telemetry.take_runs_since(self._telemetry_arm_wall)
                    if self.telemetry is not None else [])
            if not runs and self.telemetry is not None:
                self._warn_no_telemetry()
            flat_index = (self._stage_offset(event_id, sub_index)
                          + req.stage_index)
            if len(runs) > 1:
                # Multi-lap circuit (rallycross): one telemetry run per lap.
                # The splits are the per-lap stage clocks — the game records
                # each lap as its own single-lap best, and the clock at the
                # line crossing equals the official lap time. The reported
                # total covers EVERY lap, so a penalty measured against one
                # lap's finish clock would fabricate ~total-minus-lap; it is
                # measured against the sum of all laps instead. A sum that
                # falls well short of the reported total means laps went
                # unrecorded — refusing beats inventing a penalty from the gap.
                laps_s = [round(r.total_time_s, 3) for r in runs]
                lap_sum_ms = int(round(sum(r.total_time_s for r in runs) * 1000))
                if abs(time_ms - lap_sum_ms) <= _MULTI_LAP_SUM_TOL_MS:
                    splits = laps_s
                    try:
                        penalties_ms = self._stage_penalty_ms_multi(runs, time_ms)
                    except Exception as exc:
                        print(f"[STAGE] penalty detection raised: {exc}")
                else:
                    print(f"[STAGE] multi-lap telemetry incomplete "
                          f"({len(runs)} laps summing to {lap_sum_ms / 1000.0:.3f}s "
                          f"vs reported {time_ms / 1000.0:.3f}s); no splits, "
                          "no penalty")
            else:
                run = runs[0] if runs else None
                try:
                    splits = self._compute_stage_splits(
                        event_id, sub_index, req.stage_index, time_ms, run)
                except Exception as exc:
                    print(f"[STAGE] split computation raised: {exc}")
                try:
                    penalties_ms = self._stage_penalty_ms(run, time_ms)
                except Exception as exc:
                    print(f"[STAGE] penalty detection raised: {exc}")

        # Per-stage run detail: feed the RPC half of the merge (the StageEnded
        # snapshot half arrives from httpd under the same key). Clean finishes
        # and DNF close-outs both feed — the web side stores the row either way.
        if self.stage_detail is not None:
            try:
                self.stage_detail.merge_rpc(
                    (req.challenge_id, req.event_index, req.stage_index),
                    {
                        "challenge_id": req.challenge_id,
                        "event_index": req.event_index,
                        "stage_index": req.stage_index,
                        "vehicle_id": req.vehicle_id or None,
                        "livery_id": req.livery_id or None,
                        "stage_time_ms": time_ms if time_ms > 0 else None,
                        "race_status": req.race_status,
                        "recov_to_service": bool(req.recov_to_service),
                        "meters_driven": req.meters_driven or None,
                        "distance_driven": req.distance_driven or None,
                        "using_wheel": bool(req.using_wheel),
                        "using_assists": bool(req.using_assists),
                        # End-of-stage component damage snapshot (same shape the
                        # proxy path feeds for official runs).
                        "comp_damage": dmg_dict,
                        # Club runs carry the web event id; official/TT paths
                        # (httpd._record_proxy_stats) feed without one.
                        "event_id": event_id,
                        "splits": splits,
                        "flat_stage_index": flat_index,
                        # Run's physics model (the /lo/ path prefix); None on
                        # the local-server path — filtered out of the merge.
                        "physics": self._current_physics,
                    })
            except Exception as exc:  # never let detail recording break the stage flow
                print(f"[STAGE] stage-detail feed failed: {exc}")

        if event_id and self.api_client is not None and finished_cleanly:
            try:
                self.api_client.submit_stage(
                    event_id=event_id,
                    username="",  # server uses g.game_user from token
                    stage_index=req.stage_index,
                    event_index=sub_index,
                    # Raw driving time: the reported StageTime minus the
                    # penalties detected above. Scoring/display add
                    # penalties_ms back, so the official total is unchanged;
                    # the penalty column now shows what was actually applied.
                    time_ms=time_ms - penalties_ms,
                    penalties_ms=penalties_ms,
                    vehicle_id=req.vehicle_id if req.vehicle_id else None,
                    meters_driven=req.meters_driven,
                    distance_driven=req.distance_driven,
                    vehicle_mud=mud_dict,
                    comp_damage=dmg_dict,
                    using_wheel=req.using_wheel,
                    using_assists=req.using_assists,
                    race_status=req.race_status,
                    nationality_id=req.nationality_id,
                    livery_id=req.livery_id,
                    has_repaired=has_repaired,
                    repair_penalty_ms=0,  # client doesn't send this directly
                    splits=splits,
                    physics=self._current_physics,
                )
                print(f"[STAGE] Submitted to API: event={event_id} "
                      f"stage={req.stage_index} time_ms={time_ms - penalties_ms} "
                      f"penalties_ms={penalties_ms} "
                      f"splits={'yes' if splits else 'no'}")
            except Exception as exc:
                print(f"[STAGE] api_client.submit_stage() raised: {exc}")
        elif not finished_cleanly:
            dnf_stages = None
            dnf_stage_index = None
            if event_id and self.api_client is not None:
                try:
                    # time_ms=0 is ignored by the web side for markers — the
                    # stored pre-persisted time (the stage's limit) stays.
                    # The skip plan marks every stage from the wreck up to the
                    # next service area DNF at its max time, so the count-based
                    # progress resumes right after it; an empty plan keeps the
                    # legacy single-marker behavior (wrecked stage only).
                    dnf_stages = self._dnf_skip_plan(
                        event_id, sub_index, req.stage_index, req.race_status,
                        req.challenge_id)
                    # The plan's first entry IS the wrecked stage (resolved
                    # against stored progress); fall back to the rs-based
                    # guess only when the leg couldn't be resolved.
                    if dnf_stages:
                        dnf_stage_index = int(
                            dnf_stages[0].get("stage_index", req.stage_index))
                    else:
                        dnf_stage_index = ((req.stage_index - 1)
                                           if (req.race_status == 5
                                               and req.stage_index > 0)
                                           else None)
                    self.api_client.submit_stage(
                        event_id=event_id,
                        username="",  # server uses g.game_user from token
                        stage_index=req.stage_index,
                        event_index=sub_index,
                        time_ms=0,
                        # The close-out payload carries the car the player was
                        # driving — essential for service-area retirements,
                        # which happen before any stage-begin capture, so no
                        # other source of vehicle data exists.
                        vehicle_id=req.vehicle_id if req.vehicle_id else None,
                        livery_id=req.livery_id,
                        nationality_id=req.nationality_id,
                        race_status=req.race_status if req.race_status else 4,
                        mark_dnf=True,
                        dnf_stage_index=dnf_stage_index,
                        dnf_stages=dnf_stages,
                        physics=self._current_physics,
                    )
                    print(f"[STAGE] DNF marker sent (race_status={req.race_status}, "
                          f"recov_to_service={bool(req.recov_to_service)}, "
                          f"vehicle={req.vehicle_id} livery={req.livery_id} "
                          f"dnf_stage={dnf_stage_index}, skip_plan={dnf_stages})")
                except Exception as exc:
                    print(f"[STAGE] api_client.submit_stage() raised: {exc}")
            else:
                print(f"[STAGE] Not submitting (DNF close-out: race_status={req.race_status}, "
                      f"recov_to_service={bool(req.recov_to_service)})")

            # The close-out half above is keyed on the game's close-out stage
            # with flat_stage_index=None — invisible to boards. Feed a second
            # half keyed on the wrecked stage so its board row exists: partial
            # telemetry splits up to the wreck + the computed flat ordinal that
            # correlates it with results.stages_json (input/camera/tyre columns
            # fill from the same row when the game's StageEnded snapshot for
            # this stage arrives). When k IS the close-out stage both halves
            # merge into one row.
            if (self.stage_detail is not None and event_id
                    and dnf_stage_index is not None):
                try:
                    k = int(dnf_stage_index)
                    ws_splits = None
                    if self.telemetry is not None:
                        open_run = self.telemetry.take_open_run()
                        if open_run is not None and not open_run.has_wrap():
                            profile = self._stage_split_profile(
                                event_id, sub_index, k)
                            if profile is not None:
                                ws_splits = open_run.partial_segment_times(
                                    profile[2])
                    self.stage_detail.merge_rpc(
                        (req.challenge_id, req.event_index, k),
                        {
                            "challenge_id": req.challenge_id,
                            "event_index": req.event_index,
                            "stage_index": k,
                            "vehicle_id": req.vehicle_id or None,
                            "livery_id": req.livery_id or None,
                            "race_status": req.race_status if req.race_status else 4,
                            "meters_driven": req.meters_driven or None,
                            "distance_driven": req.distance_driven or None,
                            "using_wheel": bool(req.using_wheel),
                            "using_assists": bool(req.using_assists),
                            "comp_damage": dmg_dict,
                            "event_id": event_id,
                            "splits": ws_splits,
                            "flat_stage_index": (self._stage_offset(event_id, sub_index)
                                                 + k),
                            "physics": self._current_physics,
                        })
                    print(f"[STAGE] wrecked-stage detail fed (stage={k} "
                          f"splits={'yes' if ws_splits else 'no'})")
                except Exception as exc:
                    print(f"[STAGE] wrecked-stage detail feed failed: {exc}")
        elif not event_id:
            print(f"[STAGE] Cannot submit — no event_id available")

        # Build the Progress block to relay back. Source-of-truth values:
        #   - VehicleDamage / VehicleMud / Meters: this StageComplete request
        #     (the just-submitted state IS the new persisted state)
        #   - TuningSetup: the most recent stored setup for this event/user;
        #     unchanged at stage end
        #   - ChampTimeMs: sum of all completed-stage times (including this one
        #     if persisted)
        ep = self._user_progress_for_event(event_id) if event_id else None
        completed_stages = (ep or {}).get("completed_stages", []) if ep else []
        # Judge completion against THIS leg's own stage count: per-leg challenges
        # cover one leg each, and a #39 single-challenge id covers all legs but
        # the game still advances leg-by-leg — the championship-wide total would
        # tell the client to advance past stages of a leg it isn't in.
        # One layout fetch for this request; reused for the ChampTimeMs range.
        _layout = self._champ_layout(event_id) if event_id else []
        if self._per_subevent(req.challenge_id):
            event_stage_count = _layout[sub_index] if 0 <= sub_index < len(_layout) else 0
        else:
            event_stage_count = sum(_layout)

        # The StageComplete request doesn't carry TuningSetup / TyreCompound /
        # TyresRemaining — those were set at StageBegin and persisted by the
        # web side under the in_progress key, then merged into the stage entry.
        # Pull them from the latest completed stage entry (just-submitted on
        # the happy path, prior stage on DNF). A DNF close-out entry is sparse
        # (no setup of its own), so walk back to the nearest stage that has a
        # real tuning blob — otherwise a terminal damage serves the neutral
        # default setup and the driver's tune is lost at the next service.
        latest = self._last_state_entry(completed_stages)
        tuning_bytes = self._decode_tuning_b64(latest.get("tuning_setup_b64", "") or "")
        tyre_compound = int(latest.get("tyre_compound", 0) or 7)
        tyres_remaining = int(latest.get("tyres_remaining", 0) or 2)

        # A DNF close-out ends the event/leg for this player: after terminal
        # damage the game abandons the rest of the leg (it closes out the
        # following stage retired), so answering "ready for next stage" makes
        # it start one with a destroyed car and crash on Continue (backlog 32,
        # mid-leg recurrence 2026-10-28 — access violation at dirtrally2.exe +
        # 0x27d447). Single-stage events never hit this because the pre-
        # persisted time-limit value already made the stage count look done;
        # force finished for every DNF shape.
        dnf_closeout = not finished_cleanly
        if self._per_subevent(req.challenge_id):
            # Per-leg challenge: this leg's stages complete in order, so the
            # local (0-based) index reaching the leg's count means it's done.
            completed_in_event = (req.stage_index + 1) if req.race_status == 0 else req.stage_index
            all_done = event_stage_count > 0 and (
                dnf_closeout or completed_in_event >= event_stage_count)
        else:
            all_done = event_stage_count > 0 and (
                dnf_closeout or len(completed_stages) >= event_stage_count)
        # A #39 single-challenge id covers the WHOLE championship in one
        # challenge. When a leg ends cleanly with more legs left, answer the
        # ADVANCE shape instead of "finished": State=0 (between stages — the
        # proven mid-leg flow) with EventIndex pointing at the NEXT leg and
        # StageIndex 0, so the game continues within the event instead of
        # dropping to the clubs menu. The final leg keeps the finished shape.
        advance_leg = (
            req.challenge_id in self._multi_event_challenges
            and not dnf_closeout
            and all_done
            and sub_index < len(_layout) - 1)
        if advance_leg:
            target_stage_index = 0
            state_out = 0
        elif all_done:
            target_stage_index = event_stage_count - 1
            state_out = 2  # event finished
        else:
            target_stage_index = req.stage_index + 1
            state_out = 0  # between stages, ready for next StageBegin

        if state_out == 2:
            # Event finished for this player (final stage, season leg end, or
            # DNF close-out) — drop the overlay context so the writer blanks
            # the files instead of holding stale values.
            self.clear_streaming_context(
                f"event finished (sub={sub_index} dnf={dnf_closeout})")

        # ChampTimeMs: Multi-Location Rally totals the whole championship
        # (backlog 38); other modes total this rally's stages only (each
        # rally is its own challenge). Add this stage's time if the web fetch
        # hasn't seen the submission yet.
        if self._per_subevent(req.challenge_id) and event_id:
            rally_offset, rally_count = self._subevent_range(event_id, sub_index, _layout)
        else:
            rally_offset, rally_count = 0, None
        gidx = rally_offset + req.stage_index
        if self._event_mode(event_id) == "multi":
            champ_time_ms = self._time_in_range(completed_stages, 0, None)
        else:
            champ_time_ms = self._time_in_range(completed_stages, rally_offset, rally_count)
        if finished_cleanly and not any(
            int(s.get("stage_index", 0) or 0) == gidx for s in completed_stages
        ):
            champ_time_ms += time_ms

        progress = self._build_progress_dict(
            challenge_id=req.challenge_id,
            target_stage_index=target_stage_index,
            state=state_out,
            vehicle_id=req.vehicle_id or 0,
            livery_id=req.livery_id or 0,
            meters_driven=req.meters_driven or 0,
            champ_time_ms=champ_time_ms,
            has_repaired=has_repaired,
            repair_penalty_ms=0,
            vehicle_damage=self._damage_from_dict(dmg_dict),
            tyre_compound=tyre_compound,
            tyres_remaining=tyres_remaining,
            tuning_bytes=tuning_bytes,
            attempts_left=self._attempts_left_for(
                ep, completed=all_done and not advance_leg),
            vehicle_mud=self._mud_from_dict(mud_dict),
            # A #39 single-challenge id addresses its legs by EventIndex; echo
            # the leg back (per-leg challenges keep index 0). On an advance
            # answer, point at the NEXT leg instead.
            event_index=((sub_index + 1) if advance_leg
                         else (sub_index if req.challenge_id in self._multi_event_challenges
                               else 0)),
        )

        # Reward / research fields all zero — matches mid-event upstream shape.
        # When the user completes the final stage of an event, real upstream
        # presumably returns populated rewards; we have no capture of that yet,
        # so we keep zeros for now (rewards UI will show empty post-event).
        return {
            "ok": True,
            "Progress":        progress,
            "EventReward":     self._zero_reward(),
            "ChampReward":     self._zero_reward(),
            "ResearchTarget":  UInt32(0),
            "ResearchPercent": 0.0,
            "OldResearchTgt":  UInt32(0),
            "OldResearchPct":  0.0,
            "ResultCode":      0,
        }

    def _challenge_recap(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Serve RaceNetChallenges.GetChallengeRecap for locally-served challenges.

        The client's event-detail "Event Progress" tab is built from this call;
        while it was proxied upstream (the old default) club challenge ids came
        back with an empty Recap, so the tab showed no stage times and a start
        attempt on a completed leg rendered a blank screen.

        Wire shape verified against a real upstream response (capture
        20261024-032916, challenge 947604): one entry per (EventIndex,
        StageIndex) with State 0=unstarted / 2=finished plus the stage time and
        a running CumulTimeMs.  Each club championship leg is served as its own
        single-event challenge (see _serve_multi_event_club), so the recap
        covers exactly that leg's stages with EventIndex=0 and cumulative
        times — per-leg for season mode, seeded with the earlier legs' totals
        (running championship total) for Multi-Location Rally.
        """
        raw = params.get("ChallengeId") or params.get("ChallengeID")
        try:
            challenge_id = int(getattr(raw, "value", raw) or 0)
        except (TypeError, ValueError):
            return {"ok": True, "Recap": []}
        if not challenge_id:
            return {"ok": True, "Recap": []}

        event_id = self._resolve_event_id(challenge_id, "Recap")
        if not event_id:
            return {"ok": True, "Recap": []}
        sub_index = self._challenge_subevent_map.get(challenge_id, 0)
        layout = self._champ_layout(event_id)
        if not layout or not 0 <= sub_index < len(layout):
            return {"ok": True, "Recap": []}

        ep = self._user_progress_for_event(event_id)
        times_by_gidx: Dict[int, int] = {}
        for s in (ep or {}).get("completed_stages", []):
            gidx = int(s.get("stage_index", 0) or 0)
            times_by_gidx[gidx] = int(s.get("time_ms", 0) or 0)

        # #39 single-challenge id: the recap lists EVERY leg, one entry per
        # (EventIndex, StageIndex), with the running championship-wide total —
        # this is what fills the in-game "Event Progress" tab across legs.
        if challenge_id in self._multi_event_challenges:
            recap_all: List[Dict[str, Any]] = []
            cumul = 0
            for i, count_i in enumerate(layout):
                offset_i = sum(layout[:i])
                for j in range(count_i):
                    t = times_by_gidx.get(offset_i + j)
                    if t is not None:
                        state = 2
                        cumul += t
                    else:
                        state = 0
                        t = 0
                    recap_all.append({
                        "ChallengeId": challenge_id,
                        "EventIndex": i,
                        "StageIndex": j,
                        "State": state,
                        "StageTimeMs": UInt32(t),
                        "CumulTimeMs": UInt32(cumul),
                    })
            return {"ok": True, "Recap": recap_all}

        offset = sum(layout[:sub_index])
        count = layout[sub_index]
        recap: List[Dict[str, Any]] = []
        # Multi-Location Rally recaps carry the running championship total:
        # seed with every completed stage before this leg (backlog 38).
        if self._event_mode(event_id) == "multi":
            cumul = sum(t for idx, t in times_by_gidx.items() if idx < offset)
        else:
            cumul = 0
        for j in range(count):
            t = times_by_gidx.get(offset + j)
            if t is not None:
                state = 2
                cumul += t
            else:
                state = 0
                t = 0
            recap.append({
                "ChallengeId": challenge_id,
                "EventIndex": 0,
                "StageIndex": j,
                "State": state,
                "StageTimeMs": UInt32(t),
                "CumulTimeMs": UInt32(cumul),
            })
        return {"ok": True, "Recap": recap}

    def _stage_split_profile(self, event_id: str, sub_index: int,
                             stage_index: int):
        """Resolve the served stage's track/laps/limit/split-count for an event
        leg. Returns ``(legs, limit_ms, split_count)`` or None when any piece is
        unresolvable (unknown event/leg/stage, unknown track limit, or a rallycross
        stage whose split count is not yet mapped). Shared by the GetStageSplits
        answer and the telemetry split capture so both use identical resolution.
        """
        if self.api_client is None:
            return None
        try:
            ev = self.api_client.get_event(event_id)
        except Exception:
            return None
        legs = self._events_of(ev or {})
        if not 0 <= sub_index < len(legs):
            return None
        leg = legs[sub_index] or {}
        stages = leg.get("stages") or []
        if not 0 <= stage_index < len(stages):
            return None

        # Max-time limit for this exact stage (RX rows are per-lap).
        ws = stages[stage_index] or {}
        try:
            tid = int(ws.get("track_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        is_rx = False
        laps = None
        try:
            if self._leg_is_rx(ev or {}, leg):
                is_rx = True
                raw_laps = leg.get("rx_laps")
                try:
                    rx_laps = max(1, int(raw_laps)) \
                        if raw_laps is not None else None
                except (TypeError, ValueError):
                    rx_laps = None
                plan = rallycross_stage_plan(len(stages), laps=rx_laps)
                laps = plan[stage_index][1] if stage_index < len(plan) else None
        except Exception:
            pass
        limit = stage_limit_ms(tid, laps=laps)
        if is_rx:
            # Rallycross: one split per lap (the fastest split == the fastest
            # lap). The rally max-time -> count map doesn't cover RX limits.
            n = laps if laps else None
        else:
            n = split_count_for_track(tid) or split_count_for_limit(limit)
        if not n:
            return None
        return legs, limit, n

    def _warn_no_telemetry(self) -> None:
        """One-shot notice that splits fell back because no UDP data ever
        arrived on the bound port (as opposed to data arriving but no matching
        completed run, which is normal for DNFs and unwound stages)."""
        if self._telemetry_nodata_warned or self.telemetry is None:
            return
        if getattr(self.telemetry, "packets_seen", 0) > 0:
            return
        self._telemetry_nodata_warned = True
        port = getattr(self.telemetry, "port", "?")
        print(
            f"[TELEMETRY] no telemetry data received on UDP :{port} — splits "
            f"fall back to the even profile (times still record normally). DR3 "
            f"adds its own <udp> stream to the game's config at startup, so "
            f"restart the game if you changed it while running.")

    def _stage_penalty_ms(self, run: Optional[StageRun], time_ms: int) -> int:
        """Total penalty (ms) the game baked into this stage's reported
        StageTime. Two sources, both already inside the reported value:
          1. In-run clock jumps (jump start / car reset / on-stage repair):
             the game advances the stage clock instantly mid-stage; telemetry
             measures each as clock advance beyond real elapsed time
             (run.penalty_s). These are also in the run's finish clock.
          2. Report-time additions (service/repair over-time): applied after
             the clock stops, so the reported StageTime exceeds the run's
             finish clock by exactly that amount.
        Returns 0 when telemetry is unavailable or no penalty was detected; a
        sub-4s report-time excess is measurement jitter (the run ends up to 10m
        before the line, i.e. ~0.6s of clock at rally speeds), not a penalty —
        the smallest DR2 penalty is the 8-second car reset."""
        if run is None or time_ms <= 0:
            return 0
        in_run_ms = int(round(run.penalty_s * 1000))
        report_time_ms = max(0, time_ms - int(round(run.total_time_s * 1000)))
        if report_time_ms < PENALTY_FLOOR_MS:
            report_time_ms = 0
        total = in_run_ms + report_time_ms
        if total > 0:
            print(f"[STAGE] penalties {total}ms (in-run jumps {in_run_ms}ms, "
                  f"report-time {report_time_ms}ms; finish clock "
                  f"{run.total_time_s:.3f}s vs reported {time_ms / 1000.0:.3f}s)")
        return total

    def _stage_penalty_ms_multi(self, runs: List[StageRun], time_ms: int) -> int:
        """Penalty for a multi-lap stage from its per-lap telemetry runs — the
        same two sources as _stage_penalty_ms, summed over every lap: in-run
        clock jumps (each lap accumulates its own) plus the report-time excess
        of the reported total over the SUM of the laps' finish clocks (the
        single-run floor applies to that excess)."""
        if not runs or time_ms <= 0:
            return 0
        in_run_ms = int(round(sum(r.penalty_s for r in runs) * 1000))
        finish_clock_ms = int(round(sum(r.total_time_s for r in runs) * 1000))
        report_time_ms = max(0, time_ms - finish_clock_ms)
        if report_time_ms < PENALTY_FLOOR_MS:
            report_time_ms = 0
        total = in_run_ms + report_time_ms
        if total > 0:
            print(f"[STAGE] penalties {total}ms (in-run jumps {in_run_ms}ms, "
                  f"report-time {report_time_ms}ms; lap clocks sum "
                  f"{finish_clock_ms / 1000.0:.3f}s vs reported "
                  f"{time_ms / 1000.0:.3f}s)")
        return total

    def _compute_stage_splits(self, event_id: str, sub_index: int,
                              stage_index: int, time_ms: int,
                              run: Optional[StageRun]) -> Optional[List[float]]:
        """Real per-segment splits for a just-driven clean finish, from the UDP
        telemetry run that matches this stage. ``run`` is the claimed telemetry
        run (None when telemetry is off/unavailable). Returns a list of ``n``
        segment times (seconds) summing to ``time_ms/1000``, or None when no
        matching completed run is available, the split count is unknown, or the
        run has too few samples to resolve every split point.
        """
        if run is None or time_ms <= 0:
            return None
        profile = self._stage_split_profile(event_id, sub_index, stage_index)
        if profile is None:
            return None
        _legs, _limit, n = profile
        if run.has_wrap():
            # Multi-lap circuit whose distance resets each lap — per-segment split
            # points can't be resolved from a wrapping distance, so fall back to
            # the even profile rather than store wrong splits.
            print("[SPLITS] telemetry run wraps (multi-lap); using even profile")
            return None
        if run.track_length_m > 0 and run.max_distance() > 1.25 * run.track_length_m:
            # A cumulative multi-lap counter reports a total distance far beyond
            # the per-lap length field, so evenly-spaced split points can't be
            # resolved either — fall back to the even profile.
            print("[SPLITS] telemetry distance exceeds track length (multi-lap); "
                  "using even profile")
            return None
        segs = run.segment_times(n)
        if not segs:
            return None
        official_s = time_ms / 1000.0
        # Scale the measured segments to sum exactly to the official stage time
        # (the wire invariant: Splits sum ~= TotalTime). The run's own clock may
        # differ slightly from the submitted StageTime.
        scaled = scale_segments_to_total(segs, official_s)
        if not scaled:
            return None
        print(f"[SPLITS] telemetry -> {len(segs)} segments total={official_s:.3f}s "
              f"(run clock {run.total_time_s:.3f}s)")
        return scaled

    def _stage_splits(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Split times for the stage the game is about to drive.

        Live upstream capture (2026-10-31, final official EGO net club,
        tools/probe_upstream_splits.py):
            {"SplitsExist": true, "Splits": [{"Time": <f32 s>}, ...],
             "TotalTime": <f32 s>}
        the fastest time set in that event for this stage, broken into one
        entry per split point (per-segment times; they sum to TotalTime).
        The game never sends split data itself (StageComplete carries only
        the total StageTime + a ghost blob), so upstream computes them
        server-side; we synthesize an even profile from the event's fastest
        clean stage time, or from the stage's max-time limit when attempts
        exist but none finished clean. Split count follows the stage's
        max-time limit (900000ms -> 4, 1800000ms -> 8). A stage nobody has
        driven yet keeps the legacy empty stub (byte-identical to pre-fix
        behavior, proven safe in-game), as does any unknown/missing piece.
        """
        legacy = {"ok": True, "Splits": [], "Entries": []}

        def _int(key: str) -> int:
            v = params.get(key, 0)
            return int(getattr(v, "value", v) or 0)

        try:
            challenge_id = _int("ChallengeId")
            event_index = _int("EventIndex")
            stage_index = _int("StageIndex")
        except (TypeError, ValueError):
            return legacy

        if self.api_client is None:
            return legacy
        event_id = self._resolve_event_id(challenge_id, "Splits")
        if not event_id:
            return legacy
        sub_index = self._challenge_subevent_map.get(challenge_id, event_index)

        profile = self._stage_split_profile(event_id, sub_index, stage_index)
        if profile is None:
            return legacy
        legs, limit, n = profile

        offset = sum(len(l.get("stages") or []) for l in legs[:sub_index])
        best_ms, best_splits, any_attempt = self._fastest_stage_entry(
            event_id, offset + stage_index, limit)
        if best_ms <= 0:
            if not any_attempt or limit <= 0:
                # No one has driven this stage yet (first-run case — the
                # game loads it before any finish exists), or its max-time
                # limit is unknown: keep the legacy empty stub.
                return legacy
            # Attempts exist but none is clean (every run DNF'd, wrecked
            # or hit the limit): an even profile from the stage's max-time
            # limit gives the split box a reference pace instead of nothing.
            total_s = limit / 1000.0
            segs = [total_s / n] * n
            print(f"[SPLITS] challenge={challenge_id} stage={stage_index} "
                  f"n={n} total={total_s:.3f}s (even profile from max-time "
                  f"limit; no clean finish yet)")
            return {
                "ok": True,
                "SplitsExist": True,
                "Splits": [{"Time": s} for s in segs],
                "TotalTime": total_s,
            }

        total_s = best_ms / 1000.0
        if isinstance(best_splits, list) and len(best_splits) == n and all(
                isinstance(x, (int, float)) and x > 0 for x in best_splits):
            # A real telemetry-derived profile from the fastest finisher — serve
            # it verbatim (it already sums to total_s by construction).
            segs = [float(x) for x in best_splits]
            src = "real telemetry splits"
        else:
            seg_s = total_s / n
            segs = [seg_s for _ in range(n)]
            src = "even profile (no stored splits yet)"
        print(f"[SPLITS] challenge={challenge_id} stage={stage_index} "
              f"n={n} total={total_s:.3f}s ({src}, fastest {best_ms}ms)")
        return {
            "ok": True,
            "SplitsExist": True,
            "Splits": [{"Time": s} for s in segs],
            "TotalTime": total_s,
        }

    def _fastest_stage_entry(self, event_id: str, flat_stage: int,
                             limit_ms: int):
        """Fastest clean finish of one stage across all entries of an event, plus
        the per-segment split list that entry carries (if any). DNF-flagged
        entries (race_status != 0) are ignored, as is any stored value reaching
        the stage's exact time limit (the post-wreck pre-persist signature —
        genuine finishes are always strictly below their limit). Returns
        ``(best_ms, best_splits, any_attempt)``; ``best_splits`` is None when
        no candidate entry has a stored split list yet, and ``any_attempt``
        is True when at least one entry reports a time for the stage (clean
        or not) — the caller uses it to tell "nobody has driven it yet"
        from "driven but nobody finished clean".
        """
        try:
            entries = self.api_client.get_leaderboard(event_id)
        except Exception:
            return 0, None, False
        best = 0
        best_splits = None
        any_attempt = False
        for e in entries or []:
            stages = e.get("stages") or []
            if flat_stage >= len(stages):
                continue
            s = stages[flat_stage] or {}
            try:
                t = int(s.get("time_ms", 0) or 0)
                rs = int(s.get("race_status", 0) or 0)
            except (TypeError, ValueError):
                continue
            if t <= 0:
                continue
            any_attempt = True
            if rs != 0:
                continue
            if limit_ms > 0 and t >= limit_ms:
                continue
            if best == 0 or t < best:
                best = t
                sp = s.get("splits")
                best_splits = sp if isinstance(sp, list) else None
        return best, best_splits, any_attempt

    @staticmethod
    def _rally_tier_list(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream structure: double-nested TierList with only DriverID per entry
        tier_entries = [{"DriverID": i} for i in range(150)]
        return {
            "ok": True,
            "TierList": {
                "TierList": tier_entries,
                "PrevPlayerTier": 0,
                "PlayerTier": 0,
            },
        }

    @staticmethod
    def _rallycross_tier_list(params: Dict[str, Any]) -> Dict[str, Any]:
        tier_entries = [{"DriverID": i} for i in range(100)]
        return {
            "ok": True,
            "TierList": {
                "TierList": tier_entries,
                "PrevPlayerTier": 0,
                "PlayerTier": 0,
            },
        }

    @staticmethod
    def _season(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream returns {"SeasonId": 5}
        return {
            "ok": True,
            "SeasonId": 5,
        }

    @staticmethod
    def _esports_enabled(params: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "IsEnabled": False}

    @staticmethod
    def _esports_activity(params: Dict[str, Any]) -> Dict[str, Any]:
        # Real upstream: {"IsActive": false, "Type": 0}
        return {"ok": True, "IsActive": False, "Type": 0}

    @staticmethod
    def _esports_terms_status(params: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "Accepted": True}
