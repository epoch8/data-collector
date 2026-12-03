"""Локальные тесты маппера протокола → JSON API v2 Монолита (без сети)."""

from __future__ import annotations

import json
from pathlib import Path

from django.test import SimpleTestCase

from api.monolit_protocol import (
    METRIC_CODE_BY_FIELD,
    MONOLIT_MAX_PHOTO_BYTES,
    MONOLIT_MAX_TOTAL_PHOTO_BYTES,
    MONOLIT_METRIC_CODES,
    MONOLIT_TRAIT_CODES,
    PHOTO_VIEW_BY_FIELD,
    TRAIT_CODE_BY_FIELD,
    MonolitAnimalRef,
    build_monolit_protocol_payload,
    compress_photo_for_monolit,
    prepare_monolit_photos,
    resolve_category,
    select_photo_parts,
    validate_monolit_protocol_payload,
)
from api.protocol_service import ProtocolDraft, ProtocolMediaItem, ProtocolRow

DOCS_EXAMPLES = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "monolit"
    / "04-Инструкция по интеграции"
)


def _draft_cow() -> ProtocolDraft:
    draft = ProtocolDraft(
        package_id="a1b2c3d4-e5f6-7890-abcd-ef1234567890",
        project_id="krs-label",
        project_name="Korovas GT",
    )
    draft.identity = [
        ProtocolRow("scan_time", "Время сбора", value="2026-11-20T10:00:00+03:00", source="manual"),
        ProtocolRow("cow_identifier", "ID", value="22173", source="manual"),
    ]
    draft.measurements = [
        ProtocolRow(
            "weight_real",
            "Вес",
            manual="",
            inference="480",
            value="480",
            source="inference",
        ),
        ProtocolRow(
            "height_at_withers_real",
            "Холка",
            manual="134",
            inference="133.5",
            value="134",
            source="manual",
        ),
        ProtocolRow(
            "chest_girth_real",
            "Обхват",
            manual="",
            inference="190",
            value="190",
            source="inference",
        ),
        # пустой — не должен попасть в metrics
        ProtocolRow("pastern_girth_real", "Пясть", value="", source="empty"),
    ]
    draft.qualitative = [
        ProtocolRow("musculature_real", "Мускулатура", value="4", source="manual"),
        ProtocolRow(
            "musculature_real_desc",
            "Описание",
            value="Хорошо выраженная мускулатура",
            source="manual",
        ),
        ProtocolRow("udder_real", "Вымя", value="3", source="manual"),
        ProtocolRow("limbs_real", "Конечности", value="", source="empty"),
    ]
    draft.media = [
        ProtocolMediaItem(
            field_id="photo_profile_left",
            label="Профиль левый",
            path="blobs/photo_profile_left.jpg",
            filename="photo_profile_left.jpg",
        ),
        ProtocolMediaItem(
            field_id="photo_top",
            label="Сверху",
            path="blobs/photo_top.jpg",
            filename="photo_top.jpg",
        ),
        ProtocolMediaItem(
            field_id="photo_front_23_left",
            label="Перед 2/3",
            path="blobs/front.jpg",
            filename="front.jpg",
        ),
        # второй front не должен затереть первый
        ProtocolMediaItem(
            field_id="photo_front_legs",
            label="Передние ноги",
            path="blobs/legs.jpg",
            filename="legs.jpg",
        ),
    ]
    return draft


class ResolveCategoryTests(SimpleTestCase):
    def test_form_ids(self):
        self.assertEqual(resolve_category("cow"), "cow")
        self.assertEqual(resolve_category("cow_inference"), "cow")
        self.assertEqual(resolve_category("bull_inference"), "bull")
        self.assertEqual(resolve_category("young"), "young")
        self.assertIsNone(resolve_category("other"))


class MappingTablesTests(SimpleTestCase):
    def test_metric_codes_cover_openapi_enum(self):
        self.assertEqual(set(METRIC_CODE_BY_FIELD.values()), MONOLIT_METRIC_CODES)
        self.assertEqual(len(MONOLIT_METRIC_CODES), 15)

    def test_trait_codes_cover_openapi_enum(self):
        self.assertEqual(set(TRAIT_CODE_BY_FIELD.values()), MONOLIT_TRAIT_CODES)
        self.assertEqual(len(MONOLIT_TRAIT_CODES), 11)

    def test_photo_views_only_known(self):
        self.assertTrue(set(PHOTO_VIEW_BY_FIELD.values()) <= {"left", "right", "front", "rear", "top"})


class BuildPayloadTests(SimpleTestCase):
    def test_build_and_validate_cow_payload(self):
        draft = _draft_cow()
        animal = MonolitAnimalRef(farm_id=45, tag="22173", animal_id=14019, category="cow")
        payload = build_monolit_protocol_payload(draft, animal, revision=1)
        errors = validate_monolit_protocol_payload(payload)
        self.assertEqual(errors, [], errors)

        self.assertEqual(payload["farm_id"], 45)
        self.assertEqual(payload["tag"], "22173")
        self.assertEqual(payload["animal_id"], 14019)
        self.assertEqual(payload["category"], "cow")
        self.assertEqual(payload["revision"], 1)
        self.assertEqual(payload["external_id"], draft.package_id)
        self.assertEqual(payload["measured_at"], "2026-11-20T10:00:00+03:00")
        self.assertEqual(payload["photo_views"], ["left", "front", "top"])

        by_code = {m["code"]: m for m in payload["metrics"]}
        self.assertIn("live_weight", by_code)
        self.assertEqual(by_code["live_weight"]["method"], "automatic")
        self.assertEqual(by_code["live_weight"]["value"], "480")
        self.assertEqual(by_code["live_weight"]["automatic"], "480")
        self.assertNotIn("manual", by_code["live_weight"])

        self.assertEqual(by_code["withers_height"]["method"], "manual")
        self.assertEqual(by_code["withers_height"]["value"], "134")
        self.assertEqual(by_code["withers_height"]["manual"], "134")
        self.assertEqual(by_code["withers_height"]["automatic"], "133.5")

        self.assertNotIn("cannon_girth", by_code)

        traits = {t["code"]: t for t in payload["traits"]}
        self.assertEqual(traits["musculature"]["score"], "4")
        self.assertEqual(traits["musculature"]["description"], "Хорошо выраженная мускулатура")
        self.assertEqual(traits["udder"]["score"], "3")
        self.assertNotIn("limbs", traits)

    def test_photos_disabled(self):
        draft = _draft_cow()
        animal = MonolitAnimalRef(farm_id=45, tag="22173", animal_id=14019, category="cow")
        payload = build_monolit_protocol_payload(draft, animal, include_photos=False)
        self.assertEqual(payload["photo_views"], [])
        self.assertEqual(validate_monolit_protocol_payload(payload), [])

    def test_select_photo_parts_one_per_view(self):
        parts = select_photo_parts(_draft_cow())
        views = [p.view for p in parts]
        self.assertEqual(views, ["left", "front", "top"])
        self.assertEqual(parts[1].media.field_id, "photo_front_23_left")

    def test_rejects_bad_category(self):
        draft = _draft_cow()
        animal = MonolitAnimalRef(farm_id=1, tag="1", animal_id=1, category="horse")
        with self.assertRaises(ValueError):
            build_monolit_protocol_payload(draft, animal)


class DocsExamplesShapeTests(SimpleTestCase):
    """Примеры из поставки Монолита сами валидны нашим валидатором."""

    def test_official_examples_validate(self):
        if not DOCS_EXAMPLES.is_dir():
            self.skipTest("docs/monolit examples missing")
        for name in ("cow.json", "bull.json", "young.json"):
            path = DOCS_EXAMPLES / name
            data = json.loads(path.read_text(encoding="utf-8"))
            errors = validate_monolit_protocol_payload(data)
            self.assertEqual(errors, [], f"{name}: {errors}")
            # у официальных примеров description часто нет — это ок
            self.assertIsInstance(data["traits"], list)
            self.assertIsInstance(data["metrics"], list)


def _jpeg_bytes(width: int, height: int, color=(20, 80, 40), *, noise: bool = False) -> bytes:
    import io

    from PIL import Image

    if noise:
        image = Image.effect_noise((width, height), 80).convert("RGB")
    else:
        image = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class CompressPhotoTests(SimpleTestCase):
    def test_small_jpeg_passes_through(self):
        raw = _jpeg_bytes(640, 480)
        out, ctype = compress_photo_for_monolit(raw)
        self.assertEqual(ctype, "image/jpeg")
        self.assertEqual(out, raw)
        self.assertLessEqual(len(out), MONOLIT_MAX_PHOTO_BYTES)

    def test_oversized_pixels_are_shrunk(self):
        # ~30 млн пикселей > лимита 24 млн
        raw = _jpeg_bytes(6000, 5000)
        out, ctype = compress_photo_for_monolit(raw)
        self.assertEqual(ctype, "image/jpeg")
        self.assertLessEqual(len(out), MONOLIT_MAX_PHOTO_BYTES)
        from PIL import Image
        import io

        image = Image.open(io.BytesIO(out))
        self.assertLessEqual(image.size[0] * image.size[1], 24_000_000)

    def test_byte_limit_respected(self):
        raw = _jpeg_bytes(2000, 1500, noise=True)
        self.assertGreater(len(raw), 40_000)
        out, ctype = compress_photo_for_monolit(raw, max_bytes=40_000)
        self.assertEqual(ctype, "image/jpeg")
        self.assertLessEqual(len(out), 40_000)

    def test_prepare_parts_one_file_each(self):
        draft = _draft_cow()
        parts = select_photo_parts(draft)
        blobs = {
            "blobs/photo_profile_left.jpg": _jpeg_bytes(800, 600, (10, 10, 10)),
            "blobs/photo_top.jpg": _jpeg_bytes(800, 600, (200, 10, 10)),
            "blobs/front.jpg": _jpeg_bytes(800, 600, (10, 10, 200)),
        }
        files = prepare_monolit_photos(parts, blobs)
        self.assertEqual([f.view for f in files], ["left", "front", "top"])
        self.assertTrue(all(f.content_type == "image/jpeg" for f in files))
        self.assertLessEqual(
            sum(len(f.data) for f in files), MONOLIT_MAX_TOTAL_PHOTO_BYTES
        )

    def test_prepare_shrinks_large_photos_under_nginx_budget(self):
        draft = _draft_cow()
        parts = select_photo_parts(draft)
        blobs = {
            part.media.path: _jpeg_bytes(2400, 1800, noise=True) for part in parts
        }
        files = prepare_monolit_photos(parts, blobs)
        per_file = MONOLIT_MAX_TOTAL_PHOTO_BYTES // len(parts)
        self.assertTrue(all(len(f.data) <= per_file for f in files))
        self.assertLessEqual(
            sum(len(f.data) for f in files), MONOLIT_MAX_TOTAL_PHOTO_BYTES
        )
