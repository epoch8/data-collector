"""Сборка тела протокола для API v2 АИС «Монолит» (без HTTP/OAuth).

Источник: ProtocolDraft из protocol_service.
Контракт: docs/monolit/04-Инструкция по интеграции/ (OpenAPI + cow/bull/young.json).
"""

from __future__ import annotations

import io
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .protocol_service import ProtocolDraft, ProtocolMediaItem, ProtocolRow, _group_qualitative_rows

# DC field_id (без/с _real) → Monolit metric code
METRIC_CODE_BY_FIELD: dict[str, str] = {
    "weight": "live_weight",
    "weight_real": "live_weight",
    "height_at_croup": "rump_height",
    "height_at_croup_real": "rump_height",
    "height_at_withers": "withers_height",
    "height_at_withers_real": "withers_height",
    "chest_depth": "chest_depth",
    "chest_depth_real": "chest_depth",
    "chest_width_behind_shoulders": "chest_width",
    "chest_width_behind_shoulders_real": "chest_width",
    "width_at_hook_bones": "hook_width",
    "width_at_hook_bones_real": "hook_width",
    "width_at_pin_bones": "pin_width",
    "width_at_pin_bones_real": "pin_width",
    "body_length_oblique": "body_length",
    "body_length_oblique_real": "body_length",
    "rump_length_oblique": "rump_length",
    "rump_length_oblique_real": "rump_length",
    "chest_girth": "chest_girth",
    "chest_girth_real": "chest_girth",
    "pastern_girth": "cannon_girth",
    "pastern_girth_real": "cannon_girth",
    "rump_half_girth": "rump_half_girth",
    "rump_half_girth_real": "rump_half_girth",
    "head_length": "head_length",
    "head_length_real": "head_length",
    "forehead_length": "forehead_length",
    "forehead_length_real": "forehead_length",
    "forehead_width": "forehead_width",
    "forehead_width_real": "forehead_width",
}

# DC qualitative score field_id → Monolit trait code
TRAIT_CODE_BY_FIELD: dict[str, str] = {
    "overall_type": "breed_type",
    "overall_type_real": "breed_type",
    "overall_musculature": "young_musculature",
    "overall_musculature_real": "young_musculature",
    "musculature": "musculature",
    "musculature_real": "musculature",
    "head_and_neck": "head_neck",
    "head_and_neck_real": "head_neck",
    "chest_quality": "chest",
    "chest_quality_real": "chest",
    "withers_back_loin": "topline",
    "withers_back_loin_real": "topline",
    "croup": "rump",
    "croup_real": "rump",
    "ham": "thighs",
    "ham_real": "thighs",
    "udder": "udder",
    "udder_real": "udder",
    "scrotum": "scrotum",
    "scrotum_real": "scrotum",
    "limbs": "limbs",
    "limbs_real": "limbs",
}

MONOLIT_METRIC_CODES = frozenset(METRIC_CODE_BY_FIELD.values())
MONOLIT_TRAIT_CODES = frozenset(TRAIT_CODE_BY_FIELD.values())
MONOLIT_PHOTO_VIEWS = frozenset({"left", "right", "front", "rear", "top"})
MONOLIT_CATEGORIES = frozenset({"cow", "bull", "young"})

# DC camera field_id → Monolit photo_views code (один файл на ракурс)
PHOTO_VIEW_BY_FIELD: dict[str, str] = {
    "photo_profile_left": "left",
    "photo_profile_right": "right",
    "photo_top": "top",
    "photo_front_23_left": "front",
    "photo_front_23_right": "front",
    "photo_front_legs": "front",
    "photo_rear_23_left": "rear",
    "photo_rear_23_right": "rear",
}

_DECIMAL_RE = re.compile(r"^-?\d{0,6}(?:\.\d{0,3})?$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


@dataclass(frozen=True)
class MonolitAnimalRef:
    """Реквизиты животного после lookup в Монолите (или тестовые значения)."""

    farm_id: int
    tag: str
    animal_id: int
    category: str  # cow | bull | young


@dataclass
class MonolitPhotoPart:
    """Файл для multipart: имя части = код ракурса."""

    view: str
    media: ProtocolMediaItem


# Лимиты API v2: JPEG/PNG, до 5 МиБ и 24 млн пикселей на файл.
MONOLIT_MAX_PHOTO_BYTES = 5 * 1024 * 1024
MONOLIT_MAX_PHOTO_PIXELS = 24_000_000
# nginx перед API отвечает 413 уже на ~17 МиБ. Дефолтный client_max_body_size — 1 МиБ,
# поэтому сумма всех фото держится ниже, с запасом на JSON протокола и multipart.
MONOLIT_MAX_TOTAL_PHOTO_BYTES = 700 * 1024
_JPEG_QUALITIES = (55, 45, 35, 28, 22)


@dataclass(frozen=True)
class MonolitPhotoFile:
    """Готовый файл для multipart: имя части = view."""

    view: str
    data: bytes
    content_type: str
    filename: str


def _fit_pixel_budget(width: int, height: int, max_pixels: int) -> tuple[int, int]:
    pixels = width * height
    if pixels <= max_pixels or width < 1 or height < 1:
        return width, height
    scale = math.sqrt(max_pixels / pixels)
    # чуть ниже границы, чтобы округление не вылезло за лимит
    scale *= 0.99
    return max(1, int(width * scale)), max(1, int(height * scale))


def _edge_for_byte_budget(max_bytes: int) -> int:
    """Длинная сторона, с которой начинаем ужимание под заданный размер файла."""
    if max_bytes <= 200_000:
        return 1280
    if max_bytes <= 800_000:
        return 1600
    return 4096


def compress_photo_for_monolit(
    data: bytes,
    *,
    max_bytes: int = MONOLIT_MAX_PHOTO_BYTES,
    max_pixels: int = MONOLIT_MAX_PHOTO_PIXELS,
) -> tuple[bytes, str]:
    """Сжать кадр под лимиты Монолита и под бюджет одного файла.

    Если исходник уже JPEG/PNG, влезает в байты и в пиксели — возвращается как есть.
    Иначе — JPEG: сторона под пиксели и под бюджет, затем качество, при нужде ещё масштаб.
    """
    from PIL import Image, ImageOps

    if not data:
        raise ValueError("пустой файл фото")

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise ValueError(f"не удалось прочитать изображение: {exc}") from exc

    fmt = (image.format or "").upper()
    image = ImageOps.exif_transpose(image)
    width, height = image.size
    pixels_ok = width * height <= max_pixels
    size_ok = len(data) <= max_bytes
    if fmt in ("JPEG", "PNG") and pixels_ok and size_ok:
        content_type = "image/jpeg" if fmt == "JPEG" else "image/png"
        return data, content_type

    if image.mode not in ("RGB", "L"):
        background = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    elif image.mode == "L":
        image = image.convert("RGB")

    width, height = _fit_pixel_budget(*image.size, max_pixels)
    long_edge = max(width, height)
    edge_cap = _edge_for_byte_budget(max_bytes)
    if long_edge > edge_cap:
        scale = edge_cap / long_edge
        width = max(1, int(width * scale))
        height = max(1, int(height * scale))
    if (width, height) != image.size:
        image = image.resize((width, height), Image.Resampling.LANCZOS)

    best: bytes | None = None
    work = image
    for _shrink in range(12):
        for quality in _JPEG_QUALITIES:
            buf = io.BytesIO()
            work.save(buf, format="JPEG", quality=quality, optimize=True)
            encoded = buf.getvalue()
            if best is None or len(encoded) < len(best):
                best = encoded
            if len(encoded) <= max_bytes:
                return encoded, "image/jpeg"
        nw = max(1, int(work.size[0] * 0.7))
        nh = max(1, int(work.size[1] * 0.7))
        if (nw, nh) == work.size:
            break
        work = work.resize((nw, nh), Image.Resampling.LANCZOS)

    if best is None:
        raise ValueError("не удалось сжать фото")
    if len(best) > max_bytes:
        raise ValueError(
            f"фото не уложилось в {max_bytes} байт после сжатия ({len(best)} байт)"
        )
    return best, "image/jpeg"


def prepare_monolit_photos(
    parts: list[MonolitPhotoPart],
    blobs: dict[str, bytes],
) -> list[MonolitPhotoFile]:
    """Сжать выбранные ракурсы так, чтобы сумма файлов влезла в лимит nginx.

    Ключ blobs — logical path медиа. Бюджет делится поровну между ракурсами.
    """
    out: list[MonolitPhotoFile] = []
    per_file = MONOLIT_MAX_PHOTO_BYTES
    if parts:
        per_file = min(
            MONOLIT_MAX_PHOTO_BYTES,
            max(1, MONOLIT_MAX_TOTAL_PHOTO_BYTES // len(parts)),
        )
    for part in parts:
        raw = blobs.get(part.media.path)
        if raw is None:
            raise ValueError(f"нет файла для ракурса {part.view}: {part.media.path}")
        data, content_type = compress_photo_for_monolit(raw, max_bytes=per_file)
        ext = "jpg" if content_type == "image/jpeg" else "png"
        out.append(
            MonolitPhotoFile(
                view=part.view,
                data=data,
                content_type=content_type,
                filename=f"{part.view}.{ext}",
            )
        )
    return out


def resolve_category(profile_or_form_id: str) -> str | None:
    raw = (profile_or_form_id or "").strip().lower()
    if not raw:
        return None
    for cat in ("cow", "bull", "young"):
        if raw == cat or raw.startswith(f"{cat}_"):
            return cat
    return None


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _decimal_str(value: Any) -> str | None:
    if _is_blank(value):
        return None
    s = str(value).strip().replace(",", ".")
    if not _DECIMAL_RE.fullmatch(s):
        # чуть нормализуем: отрежем лишние знаки после точки
        try:
            f = float(s)
        except ValueError:
            return None
        s = f"{f:.3f}".rstrip("0").rstrip(".")
        if s == "-0":
            s = "0"
        if not _DECIMAL_RE.fullmatch(s):
            return None
    return s


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_uuid(external_id: str | None, package_id: str) -> str:
    cand = (external_id or "").strip() or (package_id or "").strip()
    if _UUID_RE.fullmatch(cand):
        return cand.lower()
    # стабильный UUID5 от package_id, чтобы локальные тесты были детерминированы
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"data-collector:{package_id}"))


def _identity_value(draft: ProtocolDraft, *field_ids: str) -> str:
    by_id = {r.field_id: r for r in draft.identity}
    for fid in field_ids:
        row = by_id.get(fid)
        if row and not _is_blank(row.value):
            return str(row.value).strip()
    return ""


def animal_tag_from_draft(draft: ProtocolDraft) -> str:
    """Номер с формы: поле «ID животного» (cow_identifier)."""
    return _identity_value(draft, "cow_identifier")


def _metric_from_row(row: ProtocolRow) -> dict[str, str] | None:
    code = METRIC_CODE_BY_FIELD.get(row.field_id)
    if not code:
        return None
    value = _decimal_str(row.value)
    if value is None:
        return None
    automatic = _decimal_str(row.inference)
    manual = _decimal_str(row.manual)
    if row.source == "manual" or (manual is not None and row.source != "inference"):
        method = "manual"
    else:
        method = "automatic"
    # если source empty, но value заполнен override'ом — method по наличию manual
    if row.source == "empty":
        method = "manual" if manual is not None else "automatic"
    out: dict[str, str] = {"code": code, "method": method, "value": value}
    if automatic is not None:
        out["automatic"] = automatic
    if manual is not None:
        out["manual"] = manual
    return out


def _traits_from_draft(draft: ProtocolDraft) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for score, desc in _group_qualitative_rows(draft.qualitative):
        if score is None:
            continue
        code = TRAIT_CODE_BY_FIELD.get(score.field_id)
        if not code or code in seen:
            continue
        if _is_blank(score.value):
            continue
        item: dict[str, str] = {"code": code, "score": str(score.value).strip()}
        if desc is not None and not _is_blank(desc.value):
            item["description"] = str(desc.value).strip()
        seen.add(code)
        out.append(item)
    return out


def select_photo_parts(draft: ProtocolDraft) -> list[MonolitPhotoPart]:
    """Выбрать до одного файла на ракурс Monolit (left/right/front/rear/top)."""
    chosen: dict[str, MonolitPhotoPart] = {}
    for media in draft.media:
        view = PHOTO_VIEW_BY_FIELD.get(media.field_id)
        if not view or view in chosen:
            continue
        chosen[view] = MonolitPhotoPart(view=view, media=media)
    # стабильный порядок как в доке
    order = ("left", "right", "front", "rear", "top")
    return [chosen[v] for v in order if v in chosen]


def build_monolit_protocol_payload(
    draft: ProtocolDraft,
    animal: MonolitAnimalRef,
    *,
    external_id: str | None = None,
    revision: int = 1,
    project: str | None = None,
    session: str | None = None,
    measured_at: str | None = None,
    sent_at: str | None = None,
    include_photos: bool = True,
) -> dict[str, Any]:
    """Собрать JSON части `protocol` для POST /protocols/ (multipart)."""
    cat = (animal.category or "").strip().lower()
    if cat not in MONOLIT_CATEGORIES:
        raise ValueError(f"Неизвестная category: {animal.category!r}")
    if revision < 1:
        raise ValueError("revision должен быть >= 1")
    tag = (animal.tag or "").strip()
    if not tag:
        raise ValueError("tag (номер метки) обязателен")
    if int(animal.farm_id) < 1 or int(animal.animal_id) < 1:
        raise ValueError("farm_id и animal_id должны быть >= 1")

    metrics: list[dict[str, str]] = []
    seen_codes: set[str] = set()
    for row in draft.measurements:
        item = _metric_from_row(row)
        if item is None:
            continue
        if item["code"] in seen_codes:
            continue
        seen_codes.add(item["code"])
        metrics.append(item)

    traits = _traits_from_draft(draft)
    photo_parts = select_photo_parts(draft) if include_photos else []
    photo_views = [p.view for p in photo_parts]

    measured = (measured_at or "").strip() or _identity_value(draft, "scan_time") or _iso_now()
    sent = (sent_at or "").strip() or _iso_now()

    return {
        "external_id": _ensure_uuid(external_id, draft.package_id),
        "revision": int(revision),
        "farm_id": int(animal.farm_id),
        "tag": tag,
        "animal_id": int(animal.animal_id),
        "category": cat,
        "project": (project or draft.project_name or draft.project_id or "").strip() or draft.project_id,
        "session": (session or draft.package_id or "").strip() or draft.package_id,
        "measured_at": measured,
        "sent_at": sent,
        "metrics": metrics,
        "traits": traits,
        "photo_views": photo_views,
    }


def validate_monolit_protocol_payload(payload: dict[str, Any]) -> list[str]:
    """Локальная проверка формы JSON по правилам OpenAPI (без сети)."""
    errors: list[str] = []
    required = (
        "farm_id",
        "tag",
        "external_id",
        "revision",
        "animal_id",
        "project",
        "session",
        "category",
        "measured_at",
        "sent_at",
        "metrics",
        "traits",
        "photo_views",
    )
    for key in required:
        if key not in payload:
            errors.append(f"нет поля {key}")

    if "external_id" in payload and not _UUID_RE.fullmatch(str(payload["external_id"])):
        errors.append("external_id должен быть UUID")
    if "category" in payload and payload["category"] not in MONOLIT_CATEGORIES:
        errors.append(f"category недопустима: {payload.get('category')!r}")
    if "revision" in payload:
        try:
            if int(payload["revision"]) < 1:
                errors.append("revision < 1")
        except (TypeError, ValueError):
            errors.append("revision не целое")

    metrics = payload.get("metrics")
    if not isinstance(metrics, list):
        errors.append("metrics должен быть массивом")
    else:
        if len(metrics) > 15:
            errors.append("metrics > 15")
        seen: set[str] = set()
        for i, m in enumerate(metrics):
            if not isinstance(m, dict):
                errors.append(f"metrics[{i}] не объект")
                continue
            code = m.get("code")
            if code not in MONOLIT_METRIC_CODES:
                errors.append(f"metrics[{i}].code неизвестен: {code!r}")
            if code in seen:
                errors.append(f"metrics дублирует code={code!r}")
            seen.add(str(code))
            if m.get("method") not in ("automatic", "manual"):
                errors.append(f"metrics[{i}].method недопустим")
            for key in ("value", "automatic", "manual"):
                if key in m and m[key] is not None and _decimal_str(m[key]) is None:
                    errors.append(f"metrics[{i}].{key} не decimal")
            if "value" not in m:
                errors.append(f"metrics[{i}] без value")

    traits = payload.get("traits")
    if not isinstance(traits, list):
        errors.append("traits должен быть массивом")
    else:
        if len(traits) > 11:
            errors.append("traits > 11")
        seen_t: set[str] = set()
        for i, t in enumerate(traits):
            if not isinstance(t, dict):
                errors.append(f"traits[{i}] не объект")
                continue
            code = t.get("code")
            if code not in MONOLIT_TRAIT_CODES:
                errors.append(f"traits[{i}].code неизвестен: {code!r}")
            if code in seen_t:
                errors.append(f"traits дублирует code={code!r}")
            seen_t.add(str(code))
            if _is_blank(t.get("score")):
                errors.append(f"traits[{i}] без score")

    views = payload.get("photo_views")
    if not isinstance(views, list):
        errors.append("photo_views должен быть массивом")
    else:
        for v in views:
            if v not in MONOLIT_PHOTO_VIEWS:
                errors.append(f"photo_views содержит неизвестный ракурс: {v!r}")

    return errors
