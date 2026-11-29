"""Streaming overlay file writer for OBS / SimHub.

Polls RpcDispatcher state on an interval and writes a handful of plain .txt
files into a target directory (defaults to ~/dr3/). OBS Text (GDI+)
and SimHub Text sources can read these files directly to display the player's
current club, event, car, etc. on stream.

Idle behaviour: while the writer is running but no current event is known it
skips writing rather than blanking the files, so overlays keep their last known
values between races. On shutdown the files are cleared (see clear_files) so
overlays go clean when DR3 isn't running. The exit behavior is
configurable: "clear" (the default) blanks the files in place so OBS sources
keep a valid file to point at, "delete" removes them entirely.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from .game_data import VEHICLES


# Filename map. Keys are internal field names; values are the on-disk filenames
# OBS / SimHub will be pointed at. Filenames are intentionally human-readable
# with spaces to make picking them in OBS source dialogs easier.
FILES: Dict[str, str] = {
    "club":         "Current Club.txt",
    "club_owner":   "Club Owner.txt",
    "members":      "Number of members.txt",
    # Championship-wide stage counter ("3 of 12"). The live StageBegin drives it
    # once driving starts; before that the web API supplies the player's resume
    # position + the authoritative total (correct for multi-location rallies).
    "stages":       "Number of Stages.txt",
    "stage_name":   "Stage Name.txt",
    "location":     "Location.txt",
    "car":          "Car.txt",
    "car_class":    "Car Class.txt",
    "leaderboard":  "Leaderboard.txt",
}

MIN_INTERVAL_SECONDS = 2.0
DEFAULT_INTERVAL_SECONDS = 5.0

# What happens to the overlay files on shutdown. "clear" blanks them in place
# so OBS keeps a valid file to read (it reports missing files as an error on
# startup); "delete" removes them from the output dir entirely.
EXIT_BEHAVIOR_CLEAR = "clear"
EXIT_BEHAVIOR_DELETE = "delete"
EXIT_BEHAVIORS = (EXIT_BEHAVIOR_CLEAR, EXIT_BEHAVIOR_DELETE)
DEFAULT_EXIT_BEHAVIOR = EXIT_BEHAVIOR_CLEAR

# Leaderboard fetches go to the web API. Cap the refresh rate so that a fast
# tick interval doesn't hammer the server with one request per user every 2s.
LEADERBOARD_MIN_REFRESH_SECONDS = 10.0
LEADERBOARD_TOP_N = 10

# Stage-progress (resume position + authoritative total) also hits the web API;
# throttle it separately. The value only changes when a stage is completed, and
# once driving starts the live StageBegin ordinal takes over anyway, so a slow
# refresh is plenty — but an event change always forces an immediate fetch.
STAGE_PROGRESS_MIN_REFRESH_SECONDS = 30.0


def _atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _format_time_ms(ms: int) -> str:
    if ms is None or ms < 0:
        return "--:--.---"
    total_seconds, millis = divmod(int(ms), 1000)
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes}:{seconds:02d}.{millis:03d}"


def _format_leaderboard(entries: List[Dict[str, Any]], limit: int = LEADERBOARD_TOP_N) -> str:
    if not entries:
        return ""
    lines: List[str] = []
    name_width = max(
        (len(str(e.get("username", ""))) for e in entries[:limit]),
        default=0,
    )
    name_width = max(name_width, 8)
    for e in entries[:limit]:
        rank = e.get("rank") or (len(lines) + 1)
        name = str(e.get("username", ""))
        t = _format_time_ms(int(e.get("total_time_ms", 0) or 0))
        lines.append(f"{rank:>2}. {name.ljust(name_width)}  {t}")
    return "\n".join(lines)


class StreamingWriter:
    def __init__(
        self,
        dispatcher: Any,
        logger: Optional[Callable[[str], None]] = None,
        verbose: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._log = logger or (lambda m: print(m))
        # Verbose-mode getter (called each tick). False -> per-tick state /
        # skip-reason lines are suppressed; errors and lifecycle events
        # always go through self._log.
        self._verbose = verbose or (lambda: False)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._interval: float = DEFAULT_INTERVAL_SECONDS
        self._output_dir: Path = Path.home() / "dr3"
        self._last_written: Dict[str, str] = {}
        self._enabled: Set[str] = set(FILES.keys())
        self._exit_behavior: str = DEFAULT_EXIT_BEHAVIOR
        self._lb_cache_text: Optional[str] = None
        self._lb_cache_ts: float = 0.0
        self._lb_cache_event_id: Optional[str] = None
        # Cached (total, current) stage progress for the current event; see
        # _maybe_fetch_stage_progress. Filled from the web API so Number of
        # Stages can show the resume position before the first StageBegin.
        self._sp_cache_event_id: Optional[str] = None
        self._sp_cache_ts: float = 0.0
        self._sp_cache_total: int = 0
        self._sp_cache_current: int = 0
        # True once a tick has seen a non-empty event_id — the set->None
        # transition (championship ended / aborted) triggers a one-time clear
        # of all overlay files, see _tick.
        self._had_event: bool = False

    def _vlog(self, msg: str) -> None:
        """Verbose log — only emits when the verbose flag is on."""
        try:
            if self._verbose():
                self._log(msg)
        except Exception:
            pass

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_interval(self, seconds: float) -> None:
        with self._lock:
            self._interval = max(MIN_INTERVAL_SECONDS, float(seconds))

    def set_output_dir(self, output_dir: Path) -> None:
        new_dir = Path(output_dir)
        with self._lock:
            old_dir = self._output_dir
            self._output_dir = new_dir
        # New directory invalidates the change-detection cache so the first
        # tick into a fresh dir actually writes the files.
        self._last_written.clear()
        # If the folder is repointed while the writer is already running, clear
        # the overlay files we left behind in the previous directory so they
        # don't linger there as stale values once we stop writing into it. Not
        # on the initial start() (the writer isn't running yet) so we never
        # touch the default folder before the user has opted in.
        if old_dir != new_dir and self.is_running():
            self._clear_dir(old_dir)

    def set_enabled(self, enabled: Iterable[str]) -> None:
        with self._lock:
            self._enabled = {k for k in enabled if k in FILES}
        # Drop change-detection entries for disabled keys so the next enable
        # forces a rewrite (in case the file on disk was edited externally).
        self._last_written = {
            k: v for k, v in self._last_written.items() if k in self._enabled
        }

    def set_exit_behavior(self, behavior: str) -> None:
        """Set what clear_files() does: EXIT_BEHAVIOR_CLEAR blanks the overlay
        files in place, EXIT_BEHAVIOR_DELETE removes them. Unknown values fall
        back to the default ("clear")."""
        with self._lock:
            self._exit_behavior = (
                behavior if behavior in EXIT_BEHAVIORS else DEFAULT_EXIT_BEHAVIOR
            )

    def _current_interval(self) -> float:
        with self._lock:
            return self._interval

    def _current_output_dir(self) -> Path:
        with self._lock:
            return self._output_dir

    def _current_enabled(self) -> Set[str]:
        with self._lock:
            return set(self._enabled)

    def start(self, interval: float, output_dir: Path) -> None:
        self.set_interval(interval)
        self.set_output_dir(output_dir)
        if self.is_running():
            return
        try:
            self._output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._log(f"[STREAM] failed to create {self._output_dir}: {exc}")
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="StreamingWriter", daemon=True,
        )
        self._thread.start()
        self._log(
            f"[STREAM] writer started, dir={self._output_dir} "
            f"interval={self._current_interval()}s"
        )

    def stop(self, timeout: float = 3.0) -> None:
        if not self.is_running():
            self._thread = None
            return
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=timeout)
        self._log("[STREAM] writer stopped")

    def _current_exit_behavior(self) -> str:
        with self._lock:
            return self._exit_behavior

    def clear_files(self) -> None:
        """Apply the exit behavior to the overlay .txt files in the current
        output dir.

        Called on shutdown so a streamer's OBS / SimHub text sources go blank
        when DR3 isn't running, rather than holding the last race's
        values. With the default "clear" behavior the files are blanked in
        place (OBS reports missing files as an error, so the files stay);
        with "delete" they are removed entirely. Only the files this writer
        owns (the FILES map) are touched, plus any leftover .tmp from an
        interrupted write; the directory and anything else in it are left
        alone. Missing files are ignored and never created.
        """
        self._clear_dir(self._current_output_dir())
        # Force a full rewrite if the writer is ever restarted into this dir.
        self._last_written.clear()

    def _clear_dir(self, out_dir: Path) -> None:
        """Blank or delete (per the exit behavior) the overlay files this
        writer owns in ``out_dir``. Leftover .tmp files are always deleted."""
        behavior = self._current_exit_behavior()
        touched: List[str] = []
        for filename in FILES.values():
            tmp = out_dir / (filename + ".tmp")
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                self._log(f"[STREAM] could not delete {tmp.name}: {exc}")
            path = out_dir / filename
            try:
                if behavior == EXIT_BEHAVIOR_DELETE:
                    path.unlink()
                    touched.append(path.name)
                elif path.exists():
                    _atomic_write(path, "")
                    touched.append(path.name)
            except FileNotFoundError:
                pass
            except OSError as exc:
                self._log(f"[STREAM] could not {behavior} {path.name}: {exc}")
        if touched:
            verb = "deleted" if behavior == EXIT_BEHAVIOR_DELETE else "blanked"
            self._log(f"[STREAM] {verb} {len(touched)} overlay file(s) in {out_dir}")

    def _loop(self) -> None:
        self._vlog(
            f"[STREAM] loop entered; interval={self._current_interval()}s "
            f"dir={self._current_output_dir()} "
            f"enabled={sorted(self._current_enabled())}"
        )
        tick_n = 0
        while not self._stop.is_set():
            tick_n += 1
            try:
                self._tick(tick_n)
            except Exception as exc:
                import traceback
                self._log(f"[STREAM] tick {tick_n} error: {exc}\n{traceback.format_exc()}")
            self._stop.wait(self._current_interval())

    def _maybe_fetch_leaderboard(self, event_id: str) -> Optional[str]:
        """Return a formatted leaderboard string, fetching if cache is stale.

        Returns None when no data is available and nothing should be written.
        """
        client = getattr(self._dispatcher, "api_client", None)
        if client is None or not event_id:
            return None

        now = time.time()
        cache_stale = (
            self._lb_cache_event_id != event_id
            or (now - self._lb_cache_ts) >= LEADERBOARD_MIN_REFRESH_SECONDS
        )
        if not cache_stale:
            return self._lb_cache_text

        try:
            entries = client.get_leaderboard(event_id) or []
        except Exception as exc:
            self._log(f"[STREAM] get_leaderboard({event_id}) failed: {exc}")
            return self._lb_cache_text  # serve stale rather than blank

        text = _format_leaderboard(entries)
        self._lb_cache_text = text or self._lb_cache_text
        self._lb_cache_event_id = event_id
        self._lb_cache_ts = now
        return self._lb_cache_text

    def _maybe_fetch_stage_progress(self, event_id: str) -> Optional[tuple[int, int]]:
        """Return ``(total_stages, current_1based)`` for the event, fetching from
        the web API when the cache is stale (event changed or older than the
        refresh cap). Returns None when nothing is available to write."""
        client = getattr(self._dispatcher, "api_client", None)
        if client is None or not event_id:
            return None
        now = time.time()
        stale = (
            self._sp_cache_event_id != event_id
            or (now - self._sp_cache_ts) >= STAGE_PROGRESS_MIN_REFRESH_SECONDS
        )
        cached = (self._sp_cache_total, self._sp_cache_current) if self._sp_cache_total else None
        if not stale:
            return cached
        try:
            result = self._dispatcher.event_stage_progress(event_id)
        except Exception as exc:
            self._log(f"[STREAM] event_stage_progress({event_id}) failed: {exc}")
            return cached  # serve stale rather than blank
        if result:
            self._sp_cache_total, self._sp_cache_current = result
            self._sp_cache_event_id = event_id
            self._sp_cache_ts = now
            return result
        return cached

    @staticmethod
    def _next_stage_name(event: Dict[str, Any], resume_1based: int) -> Optional[str]:
        """Name of the first flat stage not yet completed (the resume position),
        or None when it can't be resolved from the event's legs. Used as the
        pre-stage Stage Name.txt value — in multi-location mode the player may
        drive any stage, so this is a best-effort "next up" hint."""
        legs = event.get("events") or []
        counts = [len(leg.get("stages") or []) for leg in legs]
        flat = max(0, resume_1based - 1)
        sub, off = 0, flat
        while sub < len(counts) and off >= counts[sub]:
            off -= counts[sub]
            sub += 1
        if sub >= len(legs):
            return None
        stages = legs[sub].get("stages") or []
        if off >= len(stages):
            return None
        name = stages[off].get("name")
        return str(name) if name else None

    def _tick(self, tick_n: int = 0) -> None:
        state = self._dispatcher.get_streaming_state()
        # Official dailies and time trials have no clubs_snapshot entry, so the
        # snapshot is optional — direct DataMining labels still drive Location /
        # Car Class / Stage Name / Car for those race types.
        snapshot = state.get("clubs_snapshot") or {}

        enabled = self._current_enabled()
        if not enabled:
            self._vlog(f"[STREAM] tick {tick_n}: skip — no files enabled")
            return

        events_by_id: Dict[str, Dict[str, Any]] = {
            e.get("id", ""): e for e in (snapshot.get("events") or []) if e.get("id")
        }
        clubs_by_id: Dict[str, Dict[str, Any]] = {
            c.get("id", ""): c for c in (snapshot.get("clubs") or []) if c.get("id")
        }

        event_id = state.get("event_id") or ""
        event = events_by_id.get(event_id)
        club_id = state.get("club_id") or (event.get("club_id") if event else None)
        club = clubs_by_id.get(club_id or "")
        vehicle_id = state.get("vehicle_id")

        self._vlog(
            f"[STREAM] tick {tick_n}: state event_id={event_id!r} "
            f"club_id={club_id!r} vehicle_id={vehicle_id!r} "
            f"snapshot_events={len(events_by_id)} snapshot_clubs={len(clubs_by_id)} "
            f"event_found={event is not None} club_found={club is not None}"
        )

        # Championship ended / aborted since the last tick: blank every overlay
        # file once (per exit behavior) so OBS/SimHub text sources go empty
        # instead of holding the finished event's values. Any values this tick
        # still builds (e.g. DataMining labels for an official daily that
        # follows) are written over the cleared files below.
        if self._had_event and not event_id:
            out_dir = self._current_output_dir()
            self._clear_dir(out_dir)
            self._last_written.clear()
            self._log(f"[STREAM] event ended — cleared overlay files in {out_dir}")
        self._had_event = bool(event_id)

        values: Dict[str, str] = {}

        if club:
            if "club" in enabled:
                name = club.get("name")
                if name:
                    values["club"] = str(name)
            if "club_owner" in enabled:
                owner = club.get("created_by")
                if owner:
                    values["club_owner"] = str(owner)
            if "members" in enabled:
                members = club.get("members") or []
                values["members"] = f"{len(members)} members"

        live_ordinal = state.get("stage_ordinal")
        total = int(state.get("total_stages") or 0)
        # Authoritative (total, resume position) from the web API — lets the
        # files show "N of X" / the next stage name as soon as the event is
        # known, before any StageBegin.
        sp = (self._maybe_fetch_stage_progress(event_id)
              if (event_id and ("stages" in enabled or "stage_name" in enabled))
              else None)
        if sp:
            total = sp[0] or total
        if "stages" in enabled:
            if live_ordinal is not None:
                n = int(live_ordinal) + 1   # stage actually being driven
            elif sp:
                n = int(sp[1])              # resume position (pre-stage)
            else:
                n = None
            if n is not None and total > 0:
                values["stages"] = f"{n} of {total}"
        if "stage_name" in enabled:
            sname = state.get("stage_name")
            if not sname and sp and event:
                # Pre-stage fallback: show the stage the player would drive
                # next (first flat stage not yet completed) from the resume
                # position. The live StageBegin name always takes precedence.
                sname = self._next_stage_name(event, int(sp[1] or 1))
            if sname:
                values["stage_name"] = str(sname)

        # Club races take their labels from the event snapshot; direct
        # DataMining labels are the fallback (and the only source for official
        # dailies / time trials, which have no event entry).
        if "location" in enabled:
            location = (event.get("location") if event else None) or state.get("location")
            if location:
                values["location"] = str(location)
        if "car_class" in enabled:
            car_class = (event.get("car_class") if event else None) or state.get("car_class")
            if car_class:
                values["car_class"] = str(car_class)

        if "car" in enabled and isinstance(vehicle_id, int) and vehicle_id in VEHICLES:
            name = VEHICLES[vehicle_id].get("name")
            if name:
                values["car"] = str(name)

        if "leaderboard" in enabled and event_id:
            lb_text = self._maybe_fetch_leaderboard(event_id)
            if lb_text:
                values["leaderboard"] = lb_text

        out_dir = self._current_output_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._log(f"[STREAM] mkdir {out_dir} failed: {exc}")
            return

        if not values:
            self._vlog(
                f"[STREAM] tick {tick_n}: nothing to write — built no values "
                f"(enabled={sorted(enabled)})"
            )
            return

        # If shutdown was requested while this tick was building values (e.g.
        # blocked in the leaderboard fetch above), bail before writing. stop()
        # joins this thread and then clear_files() blanks or deletes the
        # overlay files; writing here would repopulate them after the clear,
        # defeating it.
        if self._stop.is_set():
            self._vlog(f"[STREAM] tick {tick_n}: stop requested mid-tick, not writing")
            return

        wrote: List[str] = []
        skipped_unchanged: List[str] = []
        for key, content in values.items():
            filename = FILES.get(key)
            if not filename:
                continue
            if self._last_written.get(key) == content:
                skipped_unchanged.append(key)
                continue
            try:
                _atomic_write(out_dir / filename, content)
                self._last_written[key] = content
                wrote.append(key)
            except OSError as exc:
                self._log(f"[STREAM] write {filename} failed: {exc}")
        if wrote or skipped_unchanged:
            self._vlog(
                f"[STREAM] tick {tick_n}: wrote={wrote} "
                f"unchanged={skipped_unchanged} dir={out_dir}"
            )
