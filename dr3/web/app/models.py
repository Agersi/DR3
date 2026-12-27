from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy.dialects import mysql

from .db import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    __tablename__ = 'users'

    id: int = db.Column(db.Integer, primary_key=True)
    username: str = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email: str = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash: str = db.Column(db.String(64), nullable=False)
    salt: str = db.Column(db.String(32), nullable=False)
    display_name: str = db.Column(db.String(128), nullable=False)
    country: str = db.Column(db.String(64), default='')
    bio: str = db.Column(db.Text, default='')
    created_at: datetime = db.Column(db.DateTime, default=utcnow)
    email_verified: bool = db.Column(db.Boolean, default=False)
    verify_token: str | None = db.Column(db.String(64))
    # When the pending email-verify / password-reset token was issued (expiry
    # tracking; NULL on rows predating the column — grandfathered, see
    # _token_expired in pages/views.py). Migrated additively (see
    # _ensure_user_token_columns in app/__init__.py).
    verify_token_created_at: datetime | None = db.Column(db.DateTime)
    reset_token_created_at: datetime | None = db.Column(db.DateTime)
    # PBKDF2 iteration count used for password_hash; NULL = legacy 120k,
    # transparently upgraded on next successful login (see check_password).
    password_iterations: int | None = db.Column(db.Integer)
    reset_token: str | None = db.Column(db.String(64))
    steam_account_id: int | None = db.Column(db.BigInteger)
    soft_currency: int = db.Column(db.Integer, default=500000)
    hard_currency: int = db.Column(db.Integer, default=0)
    garage_slots: int = db.Column(db.Integer, default=8)
    garage_json: str = db.Column(db.Text, default='{}')
    # Lifetime driving stats, accumulated from every completed stage the user
    # drives (club + official dailies/weeklies/monthly). Migrated additively for
    # pre-existing databases (see _ensure_user_stat_columns in app/__init__.py).
    total_distance_m: int = db.Column(db.BigInteger, default=0)
    stages_driven: int = db.Column(db.Integer, default=0)
    # Profile extras (set by the user on the account page; values themselves are
    # aggregated from stage_runs at render time). Migrated additively (see
    # _ensure_user_profile_columns in app/__init__.py).
    favorite_car_id: int | None = db.Column(db.Integer)
    favorite_location_id: int | None = db.Column(db.Integer)
    # Which of the device/play-time stats from the latest stage run are shown on
    # the public profile (all visible by default).
    show_device_name: bool = db.Column(db.Boolean, default=True)
    show_days_played: bool = db.Column(db.Boolean, default=True)
    show_seconds_played: bool = db.Column(db.Boolean, default=True)
    show_sessions: bool = db.Column(db.Boolean, default=True)

    tokens = db.relationship('GameToken', back_populates='user', cascade='all, delete-orphan')
    notifications = db.relationship('Notification', back_populates='user', cascade='all, delete-orphan')


class GameToken(db.Model):
    __tablename__ = 'game_tokens'

    id: int = db.Column(db.Integer, primary_key=True)
    user_id: int = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    token: str = db.Column(db.String(80), unique=True, nullable=False, index=True)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)
    revoked_at: datetime | None = db.Column(db.DateTime)

    user = db.relationship('User', back_populates='tokens')


def generate_game_token() -> str:
    return 'dr3_' + secrets.token_urlsafe(32)


class Club(db.Model):
    __tablename__ = 'clubs'

    id: str = db.Column(db.String(64), primary_key=True)
    name: str = db.Column(db.String(128), nullable=False)
    description: str = db.Column(db.Text, default='')
    visibility: str = db.Column(db.String(16), default='public')
    join_policy: str = db.Column(db.String(16), default='open')
    created_by: int = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)
    # JSON blobs mirroring the reference club document shape.
    admins_json: str = db.Column(db.Text, default='[]')          # [username]
    pending_requests_json: str = db.Column(db.Text, default='[]')  # [{username, requested_at}]
    invites_json: str = db.Column(db.Text, default='[]')         # [{username, invited_by, created_at}]
    cooldowns_json: str = db.Column(db.Text, default='{}')       # {username: iso-until}

    owner = db.relationship('User', foreign_keys=[created_by])
    members = db.relationship('ClubMember', back_populates='club', cascade='all, delete-orphan')


class ClubMember(db.Model):
    __tablename__ = 'club_members'

    id: int = db.Column(db.Integer, primary_key=True)
    club_id: str = db.Column(db.String(64), db.ForeignKey('clubs.id'), nullable=False, index=True)
    user_id: int = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    role: str = db.Column(db.String(16), default='member')

    club = db.relationship('Club', back_populates='members')
    user = db.relationship('User')


class ClubInvite(db.Model):
    """Shareable invite link for a club (revoked in place to keep audit info)."""

    __tablename__ = 'club_invites'

    id: int = db.Column(db.Integer, primary_key=True)
    token: str = db.Column(db.String(64), unique=True, nullable=False, index=True)
    club_id: str = db.Column(db.String(64), db.ForeignKey('clubs.id'), nullable=False)
    created_by: int = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)
    accepted_at: datetime | None = db.Column(db.DateTime)
    revoked_at: datetime | None = db.Column(db.DateTime)


class ChampionshipDraft(db.Model):
    """Unpublished championship builder state for one club."""

    __tablename__ = 'championship_drafts'

    id: str = db.Column(db.String(64), primary_key=True)
    club_id: str = db.Column(db.String(64), db.ForeignKey('clubs.id'), nullable=False, index=True)
    owner: str = db.Column(db.String(64), nullable=False)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)
    data_json: str = db.Column(db.Text, nullable=False)
    # Permanent drafts survive submit (reusable templates); regular ones are
    # deleted when the championship is created.
    permanent: bool = db.Column(db.Boolean, default=False)


class Event(db.Model):
    __tablename__ = 'events'

    id: str = db.Column(db.String(64), primary_key=True)
    schema_version: int = db.Column(db.Integer, default=2)
    name: str = db.Column(db.String(255), nullable=False)
    type: str | None = db.Column(db.String(32))
    location: str | None = db.Column(db.String(64))
    car_class: str | None = db.Column(db.String(64))
    surface: str | None = db.Column(db.String(32))
    conditions: str | None = db.Column(db.String(64))
    stages_json: str = db.Column(db.Text, default='[]')
    settings_json: str = db.Column(db.Text, default='{}')
    legs_json: str = db.Column(db.Text, default='[]')
    start_time: datetime | None = db.Column(db.DateTime)
    end_time: datetime | None = db.Column(db.DateTime)
    active: bool = db.Column(db.Boolean, default=True)
    featured: bool = db.Column(db.Boolean, default=False)
    club_id: str | None = db.Column(db.String(64), db.ForeignKey('clubs.id'), index=True)
    system: bool = db.Column(db.Boolean, default=False)
    slot_id: str | None = db.Column(db.String(128), unique=True)

    def to_dict(self) -> dict:
        import json
        return {
            'id': self.id,
            'schema_version': self.schema_version,
            'name': self.name,
            'type': self.type,
            'location': self.location,
            'car_class': self.car_class,
            'surface': self.surface,
            'conditions': self.conditions,
            'stages': json.loads(self.stages_json or '[]'),
            'settings': json.loads(self.settings_json or '{}'),
            'events': json.loads(self.legs_json or '[]'),
            'start_time': self.start_time.isoformat() if self.start_time else None,
            'end_time': self.end_time.isoformat() if self.end_time else None,
            'active': self.active,
            'featured': self.featured,
            'club_id': self.club_id,
            'system': self.system,
            'slot_id': self.slot_id,
        }


class Result(db.Model):
    """A driver's result in a CLUB championship event — the club-event truth."""
    __tablename__ = 'club_results'

    id: int = db.Column(db.Integer, primary_key=True)
    event_id: str = db.Column(db.String(64), db.ForeignKey('events.id'), nullable=False, index=True)
    username: str = db.Column(db.String(64), nullable=False, index=True)
    car: str | None = db.Column(db.String(128))
    vehicle_id: int | None = db.Column(db.Integer)
    total_time_ms: int = db.Column(db.BigInteger, default=0)
    attempts_used: int = db.Column(db.Integer, default=0)
    stages_json: str = db.Column(db.Text, default='[]')
    in_progress_json: str = db.Column(db.Text, default='{}')

    __table_args__ = (db.UniqueConstraint('event_id', 'username'),)


class ClubStageState(db.Model):
    """Per-stage heavy payloads for one driver's club result — the bulky fields
    that used to live inside club_results.stages_json / in_progress_json.

    One row per flat stage ordinal: the base64 tuning blob (MEDIUMTEXT, 16 MiB
    headroom) plus the comp_damage / vehicle_mud snapshots. Kept out of the
    result row's JSON so a long multi-leg championship can never grow a single
    cell past MySQL's TEXT cap (error 1406 on stage-complete). Read back into
    the stage entries by events.entries_for_event, so every consumer sees the
    same shape as before."""

    __tablename__ = 'club_stage_states'

    id: int = db.Column(db.Integer, primary_key=True)
    event_id: str = db.Column(db.String(64), db.ForeignKey('events.id'), nullable=False, index=True)
    username: str = db.Column(db.String(64), nullable=False, index=True)
    flat_stage_index: int = db.Column(db.Integer, nullable=False)
    tuning_setup_b64: str | None = db.Column(
        db.Text().with_variant(mysql.MEDIUMTEXT, 'mysql'))
    comp_damage_json: str | None = db.Column(db.Text)
    vehicle_mud_json: str | None = db.Column(db.Text)

    __table_args__ = (
        db.UniqueConstraint('event_id', 'username', 'flat_stage_index',
                            name='uq_club_stage_states_key'),
    )


class TimeTrialEntry(db.Model):
    """A driver's personal best on a given car at a given track + conditions +
    tyre compound + physics model — one row per user + car + track +
    conditions + compound + physics, updated by ANY run type (club stages,
    official dailies/weeklies/monthlies and time trials all post a PostTime
    carrying the run's ghost). The compound comes from the StageEnded snapshot
    (the only channel that reports it); a PostTime that lands before its
    snapshot files a compound=0 placeholder row that the stage-detail
    follow-up resolves. physics is the LO physics model of the best run
    (orig/rev/sim/epm, from the /lo/ path prefix; 'orig' for vanilla clients) —
    each model keeps its own record so an EPM best never replaces or is
    blocked by an Original one. category is stored alongside the key (not part
    of it) as the game's leaderboard-type flag of the best run; vclass likewise
    for future class-based UI. The ghost belongs to the current best run —
    every new best replaces it with its own."""
    __tablename__ = 'best_times'

    id: int = db.Column(db.Integer, primary_key=True)
    vclass: str = db.Column(db.String(8), nullable=False)
    track: str = db.Column(db.String(8), nullable=False)
    conditions: str = db.Column(db.String(8), nullable=False)
    category: int = db.Column(db.Integer, nullable=False)
    username: str = db.Column(db.String(64), nullable=False)
    stage_time_ms: int = db.Column(db.BigInteger, nullable=False)
    vehicle_id: int = db.Column(db.Integer, nullable=False)
    livery_id: int | None = db.Column(db.Integer)
    # Game nationality id (NationalityId on the PostTime / stage messages) —
    # served on the in-game TT board's Nationality field; 0 until a run
    # carries one.
    nationality_id: int = db.Column(db.Integer, nullable=False, default=0)
    # 0 = unknown (a PostTime placeholder not yet resolved by its snapshot).
    tyre_compound: int = db.Column(db.Integer, nullable=False, default=0)
    # Physics model of the best run — orig/rev/sim/epm from the LO path prefix;
    # 'orig' for vanilla clients and every pre-LO row (migration default).
    physics: str = db.Column(db.String(8), nullable=False, default='orig')
    using_wheel: bool | None = db.Column(db.Boolean)
    using_assists: bool | None = db.Column(db.Boolean)
    # MEDIUMTEXT on MySQL (16 MiB): a long stage's base64 ghost can exceed the
    # 65,535-byte TEXT cap and would otherwise 500 the whole submit (error 1406).
    ghost_data_b64: str | None = db.Column(
        db.Text().with_variant(mysql.MEDIUMTEXT, 'mysql'))
    splits_json: str | None = db.Column(db.Text)
    # Ghost-decoded penalty (ms) — informational; display paths keep reading
    # club entries / stage_runs. Set at ingest from the decoded ghost blob.
    penalties_ms: int | None = db.Column(db.BigInteger)
    # The StageRun that produced this best (NULL for pre-run_id rows and for
    # time-trial submits without a snapshot). Join target for leaderboard
    # run-metadata filters (source, input, camera, degradation, event slot).
    run_id: int | None = db.Column(db.Integer, index=True)
    submitted_at: datetime | None = db.Column(db.DateTime, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint('vehicle_id', 'track', 'conditions', 'username',
                            'tyre_compound', 'physics', name='uq_best_times_key'),
        db.Index('ix_best_times_username', 'username'),
    )


class TTLeaderboardId(db.Model):
    """Time-trial board id -> 4-tuple map, written by the
    time-trial-leaderboard-id endpoint. The id itself is deterministic per
    4-tuple (game_api._tt_lb_id) but the hash is not reversible: a gunicorn
    worker that did not serve the GetLeaderboardId call cannot decode a later
    GetLeaderboardEntries on its own (the per-token dispatcher cache is
    per-process). lo_api consults this table to pre-populate such dispatchers
    so any worker can answer a TT board fetch."""
    __tablename__ = 'tt_leaderboard_ids'

    leaderboard_id: int = db.Column(db.BigInteger, primary_key=True)
    vclass: int = db.Column(db.Integer, nullable=False)
    track: int = db.Column(db.Integer, nullable=False)
    conditions: int = db.Column(db.Integer, nullable=False)
    category: int = db.Column(db.Integer, nullable=False)


class StageRun(db.Model):
    """One row per driven stage — the merged per-stage run detail posted by the
    client (StageEnded telemetry snapshot + the StageComplete RPC, paired in
    dr2server/stage_detail.py).

    Append-only history: every run lands as its own row (no upsert), so profile
    stats are plain aggregations over the driver's rows. Fields are nullable —
    a half-merged record (only one of the two sources ever arrived, e.g. some
    DNF close-outs) stores whatever it has.
    """

    __tablename__ = 'stage_runs'

    id: int = db.Column(db.Integer, primary_key=True)
    username: str = db.Column(db.String(64), nullable=False, index=True)
    received_at: datetime = db.Column(db.DateTime, default=utcnow, index=True)
    # club / official / timetrial / event / lobby — from the StageEnded
    # challenge_type (ct=1 official, ct=2 club); ct=-1 resolves to timetrial or
    # event via the run's PostTime category in best_times, and to lobby when
    # the run never posted a PostTime (or the /lo/ route stamp says lobby).
    source_type: str = db.Column(db.String(16), default='unknown')
    event_id: str | None = db.Column(db.String(64))   # web event id (club runs only)
    challenge_id: int | None = db.Column(db.Integer)
    event_index: int = db.Column(db.Integer, default=0)
    stage_index: int = db.Column(db.Integer, default=0)
    track_id: int | None = db.Column(db.Integer)
    track_model_id: int | None = db.Column(db.Integer)
    location_id: int | None = db.Column(db.Integer)
    vehicle_id: int | None = db.Column(db.Integer)        # catalog car id
    vehicle_class_id: int | None = db.Column(db.Integer)  # class id (e.g. 97)
    time_ms: int = db.Column(db.BigInteger, default=0)
    player_finished: bool = db.Column(db.Boolean, default=False)
    player_end_status: int = db.Column(db.Integer, default=0)
    race_position: int = db.Column(db.Integer, default=0)
    distance_m: int | None = db.Column(db.BigInteger)   # NULL on DNF runs (untrusted)
    using_wheel: bool = db.Column(db.Boolean, default=False)
    using_assists: bool = db.Column(db.Boolean, default=False)
    hardcore_damage: bool = db.Column(db.Boolean, default=False)
    assists_enabled: bool = db.Column(db.Boolean, default=False)
    input_library: str | None = db.Column(db.String(64))     # lib_keyboard / lib_direct_input / ...
    input_device: str | None = db.Column(db.String(128))     # device hardware id (GUID)
    input_name: str | None = db.Column(db.String(128))       # wheel name (e.g. "Simucube 2 Pro")
    tyre_compound: int = db.Column(db.Integer, default=0)
    tyre_wear: float = db.Column(db.Float, default=0.0)
    surface_degradation_enabled: bool = db.Column(db.Boolean, default=False)
    surface_degradation_level: float = db.Column(db.Float, default=0.0)
    weather_preset_id: int = db.Column(db.Integer, default=0)
    # Full stage condition id from the StageEnded snapshot — same space as the
    # PostTime ConditionsId (weather preset + surface + degradation combined).
    conditions_id: int | None = db.Column(db.Integer)
    vr_enabled: bool = db.Column(db.Boolean, default=False)
    cam_bonnet_m: float = db.Column(db.Float, default=0.0)
    cam_bumper_m: float = db.Column(db.Float, default=0.0)
    cam_chase_close_m: float = db.Column(db.Float, default=0.0)
    cam_chase_far_m: float = db.Column(db.Float, default=0.0)
    cam_dash_m: float = db.Column(db.Float, default=0.0)
    cam_head_m: float = db.Column(db.Float, default=0.0)
    # Driver's global play counters (lifetime values from the game itself).
    g_days_played: int = db.Column(db.BigInteger, default=0)
    g_seconds_played: int = db.Column(db.BigInteger, default=0)
    g_session_count: int = db.Column(db.Integer, default=0)
    # Per-segment split times (seconds, sum ~= stage time) from client telemetry —
    # present only on clean club finishes where a matching UDP run was captured.
    splits_json: str | None = db.Column(db.Text)
    # End-of-stage component damage snapshot (the 16-field CompDamage dict from
    # the StageComplete RPC) — the tyre-click popup's data source for official
    # runs; club rows keep reading club_stage_states, TTs never carry one.
    comp_damage_json: str | None = db.Column(db.Text)
    # Flat stage ordinal within the championship (leg offset + local index) —
    # correlates club rows with results.stages_json entries.
    flat_stage_index: int | None = db.Column(db.Integer)
    # Penalties (ms) detected by the client's telemetry for official/TT runs
    # (jump start / car reset / over-time, 4s floor) — NULL when never
    # detected; club rows keep reading club_results stage entries instead.
    penalties_ms: int | None = db.Column(db.BigInteger)
    # Normalized once at ingest from input_library / camera-metres fields, so
    # leaderboard filters never re-derive them.
    input_method: str | None = db.Column(db.String(16))     # keyboard / wheel / controller
    camera_position: str | None = db.Column(db.String(16))  # bonnet / bumper / chase_close / ...

    __table_args__ = (
        db.Index('ix_stage_runs_track_vehicle', 'track_model_id', 'vehicle_id'),
        db.Index('ix_stage_runs_vehicle', 'vehicle_id'),
        db.Index('ix_stage_runs_event_slot', 'event_id', 'username', 'flat_stage_index'),
    )


class Notification(db.Model):
    __tablename__ = 'notifications'

    id: int = db.Column(db.Integer, primary_key=True)
    user_id: int = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    kind: str = db.Column(db.String(64), nullable=False)
    payload_json: str = db.Column(db.Text, default='{}')
    read: bool = db.Column(db.Boolean, default=False)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)

    user = db.relationship('User', back_populates='notifications')


class GhostDecode(db.Model):
    """Cross-worker handoff for decoded ghost data (G5). Written on every
    decodable PostTime; consulted by stage-detail + stage-complete within a
    short recency window. Pruned (>24 h) on write."""
    __tablename__ = 'ghost_decodes'

    id: int = db.Column(db.Integer, primary_key=True)
    username: str = db.Column(db.String(64), nullable=False)
    track_model_id: int = db.Column(db.Integer, nullable=False)
    time_ms: int = db.Column(db.BigInteger, nullable=False)
    splits_json: str | None = db.Column(db.Text)
    penalties_ms: int | None = db.Column(db.BigInteger)
    created_at: datetime = db.Column(db.DateTime, default=utcnow)

    __table_args__ = (
        db.Index('ix_ghost_decodes_lookup', 'username', 'track_model_id', 'created_at'),
    )


class DownloadAsset(db.Model):
    """A downloadable asset managed from the restricted /upload page.

    The LO mod area is versioned (2026-12-27): one row per uploaded version,
    each backed by ``uploads/lo-<version>.zip`` on disk. "Latest" = the highest
    version among the PUBLISHED rows (sort key in app/lo_versioning.py) — not
    the newest upload date, so unpublishing a broken release rolls players back
    to the previous number. Rows without a version (legacy) never count for
    latest."""
    __tablename__ = 'download_assets'

    id: int = db.Column(db.Integer, primary_key=True)
    key: str = db.Column(db.String(32), index=True, nullable=False)   # 'lo'
    published: bool = db.Column(db.Boolean, default=True, nullable=False)
    version: str | None = db.Column(db.String(16))      # '0.96' — stored without the v
    label: str | None = db.Column(db.String(120))       # e.g. 'BETA v0.96' (package json)
    filename: str | None = db.Column(db.String(255))     # name offered on download
    size_bytes: int | None = db.Column(db.BigInteger)
    uploaded_by: str | None = db.Column(db.String(64))
    uploaded_at: datetime | None = db.Column(db.DateTime)
    published_at: datetime | None = db.Column(db.DateTime)
