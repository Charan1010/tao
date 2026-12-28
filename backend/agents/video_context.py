"""M7 deterministic compiler. No model, synthesis, or generation provider calls."""

from __future__ import annotations

import array
import hashlib
import io
import json
import math
import re
import unicodedata
import wave
import zipfile
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath
from uuid import UUID

from PIL import Image

from backend.storage.episode_selection import LEGACY_EPISODES, select_episode_rows

PINS = {
    "m2": "51771934367",
    "m3": "51839237702",
    "m4": "51860709263",
    "m5": "51999856065",
    "m6": "52104854600",
}
FPS = 30
EPISODES = LEGACY_EPISODES


class VideoFailed(ValueError):
    """Unsafe or inconsistent M7 artifact input."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Snapshot:
    """Read only explicitly named files; never extract an arbitrary ZIP."""

    def __init__(self, path: Path):
        self.path = path
        self.archive = zipfile.ZipFile(path) if path.is_file() else None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.archive:
            self.archive.close()

    def get(self, name: str) -> bytes:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or "\\" in name:
            raise VideoFailed("Unsafe artifact path")
        if self.archive:
            try:
                item = self.archive.getinfo(name)
                if item.file_size > 64 * 1024 * 1024:
                    raise VideoFailed("Artifact item exceeds safety limit")
                return self.archive.read(item)
            except KeyError as exc:
                raise VideoFailed(f"Missing artifact file: {name}") from exc
        target = self.path / relative
        if not target.resolve().is_relative_to(self.path.resolve()) or not target.is_file():
            raise VideoFailed(f"Missing or unsafe artifact file: {name}")
        if target.stat().st_size > 64 * 1024 * 1024:
            raise VideoFailed("Artifact item exceeds safety limit")
        return target.read_bytes()

    def episode_revisions(self, stage: str) -> set[tuple[str, int]]:
        """Inventory only canonical manifest paths; never follow arbitrary ZIP paths."""
        if stage == "audio":
            manifest = "audio_timeline.json"
        elif stage == "visual":
            manifest = "visual_context.json"
        else:
            raise VideoFailed("Unknown manifest stage")
        pattern = re.compile(
            rf"artifacts/({UUID_PATTERN})/revisions/([0-9]{{4}})/attempts/{stage}-01/{manifest}"
        )
        if self.archive:
            paths = self.archive.namelist()
        else:
            paths = [
                f.relative_to(self.path).as_posix()
                for f in self.path.glob(f"artifacts/*/revisions/*/attempts/{stage}-01/{manifest}")
            ]
        found = set()
        for path in paths:
            match = pattern.fullmatch(path)
            if match is None:
                continue
            episode, rev = match.groups()
            revision = int(rev)
            if revision < 1 or rev != f"{revision:04d}":
                raise VideoFailed("Noncanonical manifest revision")
            pair = (episode, revision)
            if pair in found:
                raise VideoFailed("Duplicate episode/revision manifest")
            found.add(pair)
        return found

    def json(self, name: str) -> dict:
        obj = json.loads(self.get(name))
        if not isinstance(obj, dict):
            raise VideoFailed("Expected JSON object")
        return obj


UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class EpisodeSelection:
    episode_id: str
    revision: int

    @property
    def output_name(self) -> str:
        if self.revision == 1:
            for name, episode in EPISODES.items():
                if episode == self.episode_id:
                    return name
        return f"{self.episode_id}-r{self.revision:04d}"


def select_episodes(m5: Snapshot, m6: Snapshot, selector: str = "all") -> list[EpisodeSelection]:
    """Use the visual snapshot inventory; every chosen visual must match accepted audio."""
    audio = m5.episode_revisions("audio")
    visual = m6.episode_revisions("visual")
    rows = [{"episode_id": ep, "revision": rev} for ep, rev in sorted(visual)]
    try:
        selected = select_episode_rows(rows, selector)
    except ValueError as exc:
        raise VideoFailed(str(exc)) from exc
    pairs = [(row["episode_id"], row["revision"]) for row in selected]
    if any(pair not in audio for pair in pairs):
        raise VideoFailed("M5/M6 episode/revision manifest mismatch")
    return [EpisodeSelection(*p) for p in pairs]


def frame_boundary(sample: int, rate: int, fps: int = FPS) -> int:
    if sample < 0 or rate <= 0 or fps <= 0:
        raise VideoFailed("Invalid sample clock")
    return (sample * fps * 2 + rate) // (2 * rate)


def end_frame(total: int, rate: int, fps: int = FPS) -> int:
    if total <= 0 or rate <= 0 or fps <= 0:
        raise VideoFailed("Invalid audio duration")
    return (total * fps + rate - 1) // rate


def _normalize(token: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", token.casefold()) if ch.isalnum())


def _token_alignment(text: str, events: list[dict], aliases: dict[str, str]) -> list[dict]:
    """Match exact display tokens to measured speech events; never invent timestamps."""
    canonical = re.findall(r"\S+", text)
    tokens = [_normalize(t) for t in canonical]
    events = [
        e
        for e in events
        if e.get("boundary_type", "").endswith(".Word")
        and isinstance(e.get("start_sample"), int)
        and isinstance(e.get("end_sample"), int)
        and e["end_sample"] > e["start_sample"]
    ]
    measured = [_normalize(e["text"]) for e in events]
    measured = [aliases.get(t, t) for t in measured]
    result = [{"text": t, "start_sample": None, "end_sample": None} for t in canonical]
    # SequenceMatcher preserves order and permits safe unmatched text. Do not use
    # Azure SSML text offsets as canonical string positions.
    matcher = SequenceMatcher(None, tokens, measured, autojunk=False)
    for a, b, count in matcher.get_matching_blocks():
        for offset in range(count):
            result[a + offset].update(
                start_sample=events[b + offset]["start_sample"],
                end_sample=events[b + offset]["end_sample"],
            )
    return result


def _caption_pages(tokens: list[dict], start: int, end: int, rate: int) -> list[dict]:
    """Exact words, static fallback for uncertain timings; pages never invent word highlights."""
    pages, group = [], []
    for token in tokens:
        if group and (len(group) >= 8 or len(" ".join(t["text"] for t in group + [token])) > 64):
            pages.append(group)
            group = []
        group.append(token)
    if group:
        pages.append(group)
    result = []
    for i, group in enumerate(pages):
        timed = [t for t in group if t["start_sample"] is not None]
        # Untimed entire page: static fallback allocated a display interval,
        # explicitly not a speech timestamp. Preserve original words.
        start_sample = (
            timed[0]["start_sample"] if timed else start + (end - start) * i // len(pages)
        )
        next_start = next(
            (t["start_sample"] for g in pages[i + 1 :] for t in g if t["start_sample"] is not None),
            end,
        )
        last_end = (
            timed[-1]["end_sample"] if timed else start + (end - start) * (i + 1) // len(pages)
        )
        # Do not keep a page over a long silence/verse reading window.
        display_end = min(end, max(last_end, min(next_start, last_end + rate // 3)))
        display_start = max(start, min(start_sample, end - 1))
        if display_end <= display_start:
            display_end = min(end, display_start + 1)
        result.append(
            {
                "text": " ".join(x["text"] for x in group),
                "start_sample": display_start,
                "end_sample": display_end,
                "tokens": group,
                "timing_kind": "measured" if len(timed) == len(group) else "partial_or_static",
            }
        )
    return result


def _wave(raw: bytes, audio: dict) -> tuple[int, int, array.array]:
    if digest(raw) != audio["sha256"]:
        raise VideoFailed("M5 WAV hash mismatch")
    with wave.open(io.BytesIO(raw), "rb") as wav:
        rate, total = wav.getframerate(), wav.getnframes()
        if (
            (rate, total, wav.getnchannels(), wav.getsampwidth())
            != (
                audio["sample_rate_hz"],
                audio["total_samples"],
                audio["channels"],
                audio["sample_width_bytes"],
            )
            or wav.getnchannels() != 1
            or wav.getsampwidth() != 2
        ):
            raise VideoFailed("Unexpected M5 PCM format")
        pcm = array.array("h", wav.readframes(total))
    if len(pcm) != total:
        raise VideoFailed("Truncated M5 PCM")
    return rate, total, pcm


def _read_window(words: list[dict], start: int, end: int, rate: int, pcm: array.array):
    relevant = [
        w
        for w in words
        if isinstance(w.get("start_sample"), int)
        and isinstance(w.get("end_sample"), int)
        and start <= w["start_sample"] < end
    ]
    candidates = []
    for a, b in zip(relevant, relevant[1:], strict=False):
        x, y = a["end_sample"], b["start_sample"]
        if y - x < 2 * rate or not start <= x < y <= end:
            continue
        samples = pcm[x:y]
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768
        db = 20 * math.log10(max(rms, 1e-12))
        if db <= -55:
            candidates.append({"start_sample": x, "end_sample": y, "rms_dbfs": round(db, 2)})
    return max(candidates, key=lambda v: v["end_sample"] - v["start_sample"], default=None)


def _validate_intervals(rows: list[dict], total: int, id_key: str) -> None:
    cursor, seen = 0, set()
    for item in rows:
        if (
            item[id_key] in seen
            or item["start_sample"] != cursor
            or not isinstance(item["end_sample"], int)
            or item["end_sample"] <= cursor
        ):
            raise VideoFailed("Duplicate or non-contiguous cue/shot intervals")
        cursor = item["end_sample"]
        seen.add(item[id_key])
    if cursor != total:
        raise VideoFailed("Timeline does not cover complete audio")


def _camera(motion: str, geometry: dict | None) -> dict:
    # Bad/missing geometry means very conservative centered movement. Never
    # introduce a camera pan that can crop a known near-edge subject.
    if motion == "static":
        return {"kind": "static", "scale": 1.0, "x": 0, "y": 0}
    margin = 0.018
    if geometry and geometry.get("confidence") in {"medium", "high"}:
        box = geometry.get("subject_rect", {})
        if all(isinstance(box.get(k), (float, int)) for k in ("x", "y", "width", "height")):
            margin = max(
                0,
                min(
                    box["x"],
                    box["y"],
                    1 - box["x"] - box["width"],
                    1 - box["y"] - box["height"],
                    geometry.get("safe_crop_margin_pct", 0) / 100,
                ),
            )
            margin = min(0.035, margin * 0.5)
    scale = 1 + 2 * margin
    direction = {
        "slow_pan_left": (-1, 0),
        "slow_pan_right": (1, 0),
        "slow_pan_up": (0, -1),
        "slow_pan_down": (0, 1),
    }.get(motion, (0, 0))
    return {
        "kind": "push" if motion == "slow_push" else "drift",
        "scale": round(scale, 4),
        "x": round(direction[0] * margin * 0.5, 4),
        "y": round(direction[1] * margin * 0.5, 4),
    }


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sequence_for_m7(
    m6: Snapshot,
    prefix: str,
    timeline: dict,
    report: dict,
    shots: dict,
    storyboard: dict,
    *,
    allow_synthetic_demo: bool = False,
) -> dict:
    """Cinematic runs require their sequence manifest; ordinary M6 has one cue per shot."""
    if report.get("cinematic_refine") is not False:
        sequence = m6.json(prefix + "cinematic_sequence_manifest.json")
        if sequence["visual_cues"] != shots["visual_cues"]:
            raise VideoFailed("M6 cue manifests differ")
        return sequence
    expected_timing = "synthetic_fixture" if allow_synthetic_demo else "measured"
    if shots.get("timing_kind") != expected_timing:
        raise VideoFailed("Noncinematic M6 must use the accepted M5 timing mode")
    rows = shots["shots"]
    approved = storyboard["shots"]
    measured = timeline["shots"]
    if not (
        [s["shot_id"] for s in rows]
        == [s["shot_id"] for s in approved]
        == [s["shot_id"] for s in measured]
    ):
        raise VideoFailed("Noncinematic M6/M4/M5 shot order differs")
    cues = []
    for row, sh, timed in zip(rows, approved, measured, strict=True):
        # M6 cannot revise approved creative/timing inputs in this ordinary path.
        for field in ("asset_id", "narration_text_exact", "verse_overlay", "motion", "transition"):
            if row.get(field) != sh.get(field):
                raise VideoFailed(f"Noncinematic M6 shot differs from approved M4: {field}")
        cues.append(
            {
                "cue_id": row["shot_id"],
                "parent_shot_id": row["shot_id"],
                "asset_id": row["asset_id"],
                "asset_sha256": row["asset_sha256"],
                "asset_status": row["asset_status"],
                "start_sample": timed["start_sample"],
                "end_sample": timed["end_sample"],
                "sample_rate_hz": timeline["audio"]["sample_rate_hz"],
                "motion": row["motion"],
                "transition": row["transition"],
                "verse_overlay": row["verse_overlay"],
            }
        )
    return {
        "source": shots["source"],
        "visual_style": shots["visual_style"],
        "visual_cues": cues,
        "assessment": None,
    }


def compile_episode(
    m5: Snapshot,
    m6: Snapshot,
    name: str | EpisodeSelection,
    out: Path,
    pins: dict[str, str] | None = None,
    *,
    allow_synthetic_demo: bool = False,
) -> dict:
    """Materialize only selected verified bytes into a dedicated local render directory.

    Synthetic media is accepted only for the explicitly labelled application demo path.
    Historical CLI defaults remain strict on live M5/M6 and numeric GitHub source IDs.
    """
    explicit_pins = pins is not None
    pins = pins if pins is not None else PINS
    selector = name if isinstance(name, str) else f"{name.episode_id}/{name.revision}"
    selections = select_episodes(m5, m6, selector)
    if len(selections) != 1:
        raise VideoFailed("Compile requires exactly one episode/revision")
    selected = selections[0]
    name = selected.output_name
    episode = selected.episode_id
    revision = selected.revision
    base = f"artifacts/{episode}/revisions/{revision:04d}/attempts/"
    p, a = base + "visual-01/", base + "audio-01/"
    ctx = m6.json(p + "visual_context.json")
    source = ctx["source"]
    if source.get("source_id_kind") == "application":
        try:
            valid_pins = explicit_pins and all(
                str(UUID(pins[name])) == pins[name] for name in ("m2", "m3", "m4", "m5", "m6")
            )
        except (KeyError, ValueError, TypeError, AttributeError):
            valid_pins = False
        if not valid_pins:
            raise VideoFailed("Application compilation requires exact explicit UUID run pins")
    elif allow_synthetic_demo:
        raise VideoFailed("Synthetic demo is restricted to the explicit application source path")
    if (
        source["episode_id"] != episode
        or source["revision"] != revision
        or any(str(source[f"{k}_run_id"]) != pins[k] for k in ("m2", "m3", "m4", "m5"))
    ):
        raise VideoFailed("Pinned source mismatch")
    required = {
        "m2_evidence.json",
        "script.json",
        "storyboard.json",
        "audio_direction.json",
        "audio_timeline.json",
    }
    if required - set(source["sha256"]):
        raise VideoFailed("M6 source manifest lacks required provenance")
    for file, expected in source["sha256"].items():
        if digest(m6.get(p + "source/" + file)) != expected:
            raise VideoFailed(f"Source hash mismatch: {file}")
    timeline = m5.json(a + "audio_timeline.json")
    if m5.get(a + "audio_timeline.json") != m6.get(p + "source/audio_timeline.json"):
        raise VideoFailed("M5/M6 timing bytes differ")
    if timeline["status"] != "ready" or bool(timeline.get("synthetic")) != allow_synthetic_demo:
        raise VideoFailed("M5 timeline does not match the authorized execution mode")
    if allow_synthetic_demo and source.get("fixture") is not True:
        raise VideoFailed("Synthetic demo must have an explicitly marked fixture source")
    if (
        timeline["source"]["episode_id"] != episode
        or timeline["source"].get("revision") != revision
    ):
        raise VideoFailed("M5 episode mismatch")
    raw_wav = m5.get(a + "narration.wav")
    rate, total, pcm = _wave(raw_wav, timeline["audio"])
    if total / rate > 180:
        raise VideoFailed("Measured episode exceeds portrait profile duration")
    report = m6.json(p + "visual_report.json")
    manifest = m6.json(p + "asset_manifest.json")
    shots = m6.json(p + "shot_visual_manifest.json")
    sb = m6.json(p + "source/storyboard.json")
    script = m6.json(p + "source/script.json")
    direction = m6.json(p + "source/audio_direction.json")
    evidence = m6.json(p + "source/m2_evidence.json")["evidence"]
    noncinematic = report.get("cinematic_refine") is False
    if (
        bool(report.get("synthetic")) != allow_synthetic_demo
        or (allow_synthetic_demo and not noncinematic)
        or not report.get("technical_handoff_ready")
        or (not noncinematic and not shots.get("technical_handoff_ready"))
    ):
        raise VideoFailed("M6 technical handoff is not ready")
    seq = sequence_for_m7(
        m6, p, timeline, report, shots, sb, allow_synthetic_demo=allow_synthetic_demo
    )
    for value in (manifest, shots, seq):
        if value["source"] != source or value.get("visual_style") != report["visual_style"]:
            raise VideoFailed("M6 source or style envelopes differ")
    cues = seq["visual_cues"]
    _validate_intervals(timeline["shots"], total, "shot_id")
    _validate_intervals(cues, total, "cue_id")
    timed = {s["shot_id"]: s for s in timeline["shots"]}
    approved = {s["shot_id"]: s for s in sb["shots"]}
    # Whitespace is layout only; exact approved canonical words and punctuation must match.
    normalize_space = lambda text: " ".join(text.split())  # noqa: E731
    if normalize_space(" ".join(s["narration_text_exact"] for s in sb["shots"])) != normalize_space(
        script["canonical_spoken_sequence"]["spoken_text"]
    ):
        raise VideoFailed("M4 narration differs from canonical M3 text")
    if list(approved) != list(timed):
        raise VideoFailed("M4/M5 shot order differs")
    parent_order = list(dict.fromkeys(c["parent_shot_id"] for c in cues))
    if parent_order != list(timed):
        raise VideoFailed("M6 shot parent order differs")
    for sid, t in timed.items():
        cr = [c for c in cues if c["parent_shot_id"] == sid]
        if cr[0]["start_sample"] != t["start_sample"] or cr[-1]["end_sample"] != t["end_sample"]:
            raise VideoFailed("M6 cue partition changes M5 shot interval")
        if any(c["sample_rate_hz"] != rate for c in cr):
            raise VideoFailed("M6 cue sample clock differs")
    for word in timeline["words"]:
        t = timed.get(word.get("shot_id"))
        if t is None or not (
            t["start_sample"] <= word["start_sample"] <= word["end_sample"] <= t["end_sample"]
        ):
            raise VideoFailed("Measured word event outside its shot interval")
    public = out / "public" / "media"
    public.mkdir(parents=True, exist_ok=True)
    (public / "narration.wav").write_bytes(raw_wav)
    asset_files = {}
    selected_assets = list(manifest["assets"])
    insert_ids = {c["asset_id"] for c in cues if c["asset_id"] and c["asset_id"].startswith("I")}
    if insert_ids:
        insert_manifest = m6.json(p + "insert_manifest.json")
        if insert_manifest["source"] != source:
            raise VideoFailed("M6 insert source differs")
        selected_assets.extend(a for a in insert_manifest["inserts"] if a["asset_id"] in insert_ids)
    for img in selected_assets:
        if (
            img["asset_id"] in asset_files
            or not img.get("file")
            or img["status"] not in {"ready_for_review", "needs_review"}
        ):
            raise VideoFailed("Duplicate or missing selected asset")
        path = "artifacts/" + img["file"]
        if not path.startswith(p + "assets/"):
            raise VideoFailed("Selected image outside expected M6 attempt")
        raw = m6.get(path)
        if digest(raw) != img["sha256"]:
            raise VideoFailed("M6 selected image hash mismatch")
        with Image.open(io.BytesIO(raw)) as image:
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            if image.size != (img["width"], img["height"]) or image.format not in {"PNG", "JPEG"}:
                raise VideoFailed("M6 selected image geometry differs")
            ext = "png" if image.format == "PNG" else "jpg"
        filename = f"{img['asset_id']}.{ext}"
        if not re.fullmatch(r"[AI]\d+\.(?:jpg|png)", filename):
            raise VideoFailed("Invalid asset identifier")
        (public / filename).write_bytes(raw)
        asset_files[img["asset_id"]] = {
            "path": "media/" + filename,
            "sha256": img["sha256"],
            "status": img["status"],
        }
    # No invented geometry when the actual M6 assessment is absent/invalidated.
    geometry = {
        g["asset_id"]: g
        for g in (seq.get("assessment") or {}).get("geometry", [])
        if g["asset_id"] not in seq.get("geometry_invalidated_asset_ids", [])
    }
    compiled = []
    for i, cue in enumerate(cues):
        sid = cue["parent_shot_id"]
        asset = cue["asset_id"]
        sh = approved[sid]
        if asset is not None and (
            asset not in asset_files
            or asset_files[asset]["sha256"] != cue["asset_sha256"]
            or asset_files[asset]["status"] != cue.get("asset_status")
        ):
            raise VideoFailed("M6 cue references wrong selected image")
        if asset is None and not cue.get("verse_overlay"):
            raise VideoFailed("Null picture without approved programmatic card")
        if cue.get("verse_overlay") != sh.get("verse_overlay"):
            raise VideoFailed("M6 verse overlay differs from M4")
        x, y = frame_boundary(cue["start_sample"], rate), frame_boundary(cue["end_sample"], rate)
        if i == len(cues) - 1:
            y = end_frame(total, rate)
        if y <= x:
            raise VideoFailed("Cue quantized to zero frames")
        transition = "dissolve" if cue["transition"] == "dissolve" and asset else "cut"
        compiled.append(
            {
                "cue_id": cue["cue_id"],
                "parent_shot_id": sid,
                "asset_id": asset,
                "media": asset_files[asset]["path"] if asset else None,
                "asset_sha256": asset_files[asset]["sha256"] if asset else None,
                "asset_status": asset_files[asset]["status"] if asset else "programmatic_card",
                "start_frame": x,
                "end_frame": y,
                "start_sample": cue["start_sample"],
                "end_sample": cue["end_sample"],
                "camera": _camera(cue["motion"], geometry.get(asset)),
                "transition": transition,
                "verse_group": None,
            }
        )
    # Group consecutive source-identical verse cards. Verify complete exact verse.
    groups = []
    for cue, cc in zip(cues, compiled, strict=True):
        overlay = cue.get("verse_overlay")
        if not overlay:
            continue
        s = overlay["source"]
        matches = [
            e
            for e in evidence
            if e["locus"] == s["locus"] and e["verification_status"] == "verified_quote"
        ]
        if not matches or not any(
            e["original_text"] == s["original_text"]
            and e["english_translation"] == s["english_translation"]
            for e in matches
        ):
            raise VideoFailed("Verse text is not exact verified M2 evidence")
        if (
            groups
            and groups[-1]["locus"] == s["locus"]
            and groups[-1]["beat_id"] == approved[cue["parent_shot_id"]].get("beat_id")
            and groups[-1]["end_sample"] == cue["start_sample"]
        ):
            group = groups[-1]
            group["end_sample"] = cue["end_sample"]
        else:
            group = {
                "id": len(groups),
                "locus": s["locus"],
                "beat_id": approved[cue["parent_shot_id"]].get("beat_id"),
                "evidence_id": s.get("evidence_id"),
                "receipt_id": s.get("receipt_id"),
                "work": s["work"],
                "sanskrit": s["original_text"],
                "english": s["english_translation"],
                "translator": s["translator"],
                "translation_license": s["translation_license"],
                "source_url": s["source_url"],
                "start_sample": cue["start_sample"],
                "end_sample": cue["end_sample"],
            }
            groups.append(group)
        cc["verse_group"] = group["id"]
    recitations = timeline.get("recitations", [])
    if not isinstance(recitations, list):
        raise VideoFailed("Invalid M5 recitation metadata")
    consumed = set()
    for group in groups:
        fits = [
            (i, r)
            for i, r in enumerate(recitations)
            if isinstance(r, dict)
            and r.get("locus") == group["locus"]
            and isinstance(r.get("start_sample"), int)
            and isinstance(r.get("end_sample"), int)
            and group["start_sample"] <= r["start_sample"] < r["end_sample"] <= group["end_sample"]
        ]
        if len(fits) > 1:
            raise VideoFailed("Multiple recitations for one verse card group")
        if fits:
            i, rec = fits[0]
            a, b = rec["start_sample"], rec["end_sample"]
            if (
                not group["evidence_id"]
                or not group["receipt_id"]
                or rec.get("text") != group["sanskrit"]
                or rec.get("evidence_id") != group["evidence_id"]
                or rec.get("receipt_id") != group["receipt_id"]
                or rec.get("locale") != "hi-IN"
                or rec.get("synthetic") != timeline["synthetic"]
                or hashlib.sha256(pcm[a:b].tobytes()).hexdigest() != rec.get("pcm_sha256")
            ):
                raise VideoFailed("M5 recitation differs from verified verse or measured PCM")
            if any(w["start_sample"] < b and w["end_sample"] > a for w in timeline["words"]):
                raise VideoFailed("English caption word overlaps measured recitation")
            rms = math.sqrt(sum(v * v for v in pcm[a:b]) / (b - a)) / 32768
            group["read_window"] = {
                "start_sample": a,
                "end_sample": b,
                "rms_dbfs": round(20 * math.log10(max(rms, 1e-12)), 2),
                "kind": "spoken_recitation",
            }
            consumed.add(i)
        else:
            group["read_window"] = _read_window(
                timeline["words"], group["start_sample"], group["end_sample"], rate, pcm
            )
    if len(consumed) != len(recitations):
        raise VideoFailed("M5 recitation not matched to a verified verse card")
    aliases = {}
    for span in direction["performance_spans"]:
        for pronunciation in span.get("pronunciation", []):
            if pronunciation.get("alias"):
                aliases[_normalize(pronunciation["alias"])] = _normalize(pronunciation["term"])
    captions = []
    unmatched = 0
    for sid, sh in approved.items():
        t = timed[sid]
        events = [w for w in timeline["words"] if w.get("shot_id") == sid]
        tokens = _token_alignment(sh["narration_text_exact"], events, aliases)
        unmatched += sum(w["start_sample"] is None for w in tokens)
        captions.extend(_caption_pages(tokens, t["start_sample"], t["end_sample"], rate))
    warnings = list(report.get("quality_warnings", []))
    if noncinematic:
        warnings.append({"reason": "noncinematic_M6_no_sequence_assessment_conservative_camera"})
    elif not seq.get("assessment"):
        warnings.append({"reason": "missing_M6_sequence_assessment_conservative_camera"})
    if unmatched:
        warnings.append({"reason": "caption_unmatched_tokens_static_fallback", "count": unmatched})
    for x, y in zip(captions, captions[1:], strict=False):
        if x["end_sample"] > y["start_sample"]:
            x["end_sample"] = y["start_sample"]
            if x["end_sample"] <= x["start_sample"]:
                raise VideoFailed("Caption display intervals conflict; review alignment")
    plan = {
        "schema_version": "m7-render-v1",
        "episode": name,
        "episode_id": episode,
        "revision": source["revision"],
        "pinned_runs": pins,
        **(
            {"source_id_kind": "application"}
            if source.get("source_id_kind") == "application"
            else {}
        ),
        **({"demo": True} if allow_synthetic_demo else {}),
        "source_sha256": source["sha256"],
        "fps": FPS,
        "width": 1080,
        "height": 1920,
        "sample_rate_hz": rate,
        "total_samples": total,
        "duration_frames": end_frame(total, rate),
        "audio": {"path": "media/narration.wav", "sha256": digest(raw_wav)},
        "visual_style": report["visual_style"],
        "cues": compiled,
        "verse_groups": groups,
        "captions": captions,
        "technical_handoff_ready": True,
        "publication_blocked": bool(
            allow_synthetic_demo
            or report.get("publication_blocked")
            or shots.get("publication_blocked")
            or any(a["status"] != "ready_for_review" for a in asset_files.values())
        ),
        "quality_warnings": warnings,
        "audio_warnings": timeline["warnings"],
        "editor": "deterministic",
        "motion_mode": "template",
    }
    _write_json(out / "render_plan.json", plan)
    _write_json(
        out / "motion_plan.json",
        {
            "schema_version": "m7-motion-v1",
            "editor": "deterministic",
            "motion_mode": "template",
            "cues": [
                {
                    k: c[k]
                    for k in ("cue_id", "parent_shot_id", "camera", "transition", "verse_group")
                }
                for c in compiled
            ],
        },
    )

    def timecode(sample):
        millis = sample * 1000 // rate
        return (
            f"{millis // 3600000:02d}:{millis // 60000 % 60:02d}:"
            f"{millis // 1000 % 60:02d}.{millis % 1000:03d}"
        )

    # Optional player captions retain original typography; burn-in uses exact same pages.
    vtt = (
        "WEBVTT\n\n"
        + "\n\n".join(
            f"{timecode(c['start_sample'])} --> {timecode(c['end_sample'])}\n{c['text']}"
            for c in captions
        )
        + "\n"
    )
    (out / "captions.vtt").write_text(vtt, encoding="utf-8")
    _write_json(
        out / "credits.json",
        {
            "verses": [
                {
                    k: g[k]
                    for k in ("work", "locus", "translator", "translation_license", "source_url")
                }
                for g in groups
            ]
        },
    )
    return plan
