"""Evidence upload compression: images -> WebP q85 (1920px cap).

Unit tests pin ``normalize_evidence_image``; endpoint tests upload real
files through POST /api/v1/tasks/{id}/evidence with a stubbed storage
backend and verify the STORED bytes.
"""
import asyncio
import hashlib
import io
from uuid import UUID

import pytest
from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.cache as cache_module
from app.core.security import get_password_hash
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.modules.auth import router as auth_router
from app.modules.departments.models import Department
from app.modules.tasks import router as tasks_router
from app.modules.tasks.evidence_image import normalize_evidence_image
from app.modules.tasks.models.task import Task, TaskStatus
from app.modules.users.models import Role, User

PASSWORD = "StrongPass!123"
SA_ID = UUID("b1111111-1111-1111-1111-111111111111")
TASK_ID = UUID("e0000000-0000-0000-0000-000000000001")


# --------------------------------------------------------------------------
# Image builders (fabricated test data only, never real files)
# --------------------------------------------------------------------------
def _photo_jpeg(width: int = 3000, height: int = 2000) -> bytes:
    """Noisy photo-like JPEG: smooth gradient + texture + UI-ish blocks."""
    base = Image.new("RGB", (width, height))
    px = base.load()
    for y in range(height):
        for x in range(0, width, 16):
            px[x, y] = (x * 255 // width, y * 255 // height, 128)
    noise = Image.effect_noise((width, height), 32).convert("RGB")
    img = Image.blend(base, noise, 0.35)
    draw = ImageDraw.Draw(img)
    draw.rectangle([width // 4, height // 4, width // 2, height // 2], fill=(200, 40, 40))
    draw.rectangle([width // 2, height // 2, 3 * width // 4, 3 * height // 4], fill=(40, 120, 200))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _text_screenshot_png(width: int = 2560, height: int = 1440) -> bytes:
    """White screenshot with dark text lines (what a KPI screenshot looks like)."""
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=30)
    lines = [
        "KPI Evidence 2026-12-02",
        "Task completed: 120 units (target 100)",
        "Department: Production  |  Employee: Test User",
        "Score: 95.0%  |  Status: Approved",
    ]
    y = 120
    for line in lines:
        draw.text((120, y), line, fill="black", font=font)
        y += 90
    draw.rectangle([120, y + 20, width - 120, y + 260], outline="black", width=4)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _small_png() -> bytes:
    img = Image.new("RGB", (800, 600), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.ellipse([100, 100, 300, 300], fill=(30, 90, 160))
    draw.text((350, 280), "small", fill="black")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _minimal_pdf() -> bytes:
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF\n"
    )


def _dark_mask_stats(png_or_webp_bytes: bytes) -> tuple[int, tuple[int, int, int, int]]:
    """(dark-pixel count, dark-pixel bounding box) of an image."""
    with Image.open(io.BytesIO(png_or_webp_bytes)) as img:
        gray = img.convert("L")
        mask = gray.point(lambda p: 255 if p < 128 else 0)
        bbox = mask.getbbox()
        hist = mask.histogram()
        return hist[255], bbox


# --------------------------------------------------------------------------
# Unit tests: normalize_evidence_image
# --------------------------------------------------------------------------
def test_photo_jpeg_shrinks_to_webp_within_cap():
    raw = _photo_jpeg()
    assert len(raw) > 500_000  # the fixture really is a big photo
    out = normalize_evidence_image(raw)
    assert len(out) < len(raw)
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "WEBP"
        assert max(img.size) == 1920
        assert img.size == (1920, 1280)


def test_text_screenshot_keeps_dimensions_within_cap_and_text_survives():
    raw = _text_screenshot_png()
    out = normalize_evidence_image(raw)
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "WEBP"
        assert img.size == (1920, 1080)
    # Legibility proxy: the dark text strokes must survive the re-encode.
    # Compare against the same downscale saved losslessly (PNG).
    with Image.open(io.BytesIO(raw)) as img:
        img.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        ref = io.BytesIO()
        img.save(ref, format="PNG")
    ref_count, ref_bbox = _dark_mask_stats(ref.getvalue())
    out_count, out_bbox = _dark_mask_stats(out)
    assert ref_count > 0
    assert abs(out_count - ref_count) / ref_count < 0.25
    for a, b in zip(out_bbox, ref_bbox):
        assert abs(a - b) <= 5


def test_small_image_is_never_upscaled():
    out = normalize_evidence_image(_small_png())
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "WEBP"
        assert img.size == (800, 600)


def test_garbage_bytes_rejected():
    with pytest.raises(ValueError, match="Invalid image data"):
        normalize_evidence_image(b"this is not an image at all" * 10)


def test_truncated_jpeg_rejected():
    raw = _photo_jpeg(800, 600)
    with pytest.raises(ValueError, match="Invalid image data"):
        normalize_evidence_image(raw[: len(raw) // 2])


def test_oversized_pixels_rejected():
    huge = Image.new("RGB", (5000, 4000), "white")
    buf = io.BytesIO()
    huge.save(buf, format="PNG")
    with pytest.raises(ValueError, match="dimensions are too large"):
        normalize_evidence_image(buf.getvalue())


def test_exif_metadata_is_stripped():
    img = Image.new("RGB", (800, 600), "white")
    exif = Image.Exif()
    exif[Image.ExifTags.Base.ImageDescription] = "SECRET-MARKER-DO-NOT-KEEP"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    out = normalize_evidence_image(buf.getvalue())
    assert b"SECRET-MARKER-DO-NOT-KEEP" not in out
    with Image.open(io.BytesIO(out)) as decoded:
        assert dict(decoded.getexif()) == {}


def test_png_transparency_survives_as_rgba_webp():
    img = Image.new("RGBA", (800, 600), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([100, 100, 300, 300], fill=(30, 90, 160, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    out = normalize_evidence_image(buf.getvalue())
    with Image.open(io.BytesIO(out)) as decoded:
        assert decoded.format == "WEBP"
        assert decoded.mode == "RGBA"


# --------------------------------------------------------------------------
# Endpoint tests: POST /api/v1/tasks/{id}/evidence
# --------------------------------------------------------------------------
class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)

    def scan_iter(self, match=None):
        import fnmatch

        for key in list(self.store):
            if match is None or fnmatch.fnmatch(key, match):
                yield key


@pytest.fixture()
def world(tmp_path, monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(cache_module, "_client", fake)
    monkeypatch.setattr(cache_module, "_client_unavailable", False)
    auth_router.limiter.enabled = False

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c))
        async with factory() as db:
            role = Role(id=UUID("aa000000-0000-0000-0000-000000000001"), name="Super Admin")
            db.add(role)
            db.add(Department(id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"), name="Alpha"))
            await db.flush()
            db.add(User(
                id=SA_ID, email="sa@example.com", first_name="sa",
                last_name="Test", hashed_password=get_password_hash(PASSWORD),
                local_password_enabled=True, must_change_password=False,
                is_active=True, role_id=role.id,
            ))
            db.add(Task(id=TASK_ID, title="Evidence task", status=TaskStatus.DRAFT, owner_id=SA_ID))
            await db.commit()

    asyncio.run(_init())

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "sa@example.com", "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        client.headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        yield client
    app.dependency_overrides.pop(get_db, None)
    auth_router.limiter.enabled = True


@pytest.fixture()
def captured_storage(monkeypatch):
    captured = {}

    async def fake_upload(file, folder, *, content_type=None):
        captured["filename"] = file.filename
        captured["folder"] = folder
        captured["content_type"] = content_type
        captured["bytes"] = await file.read()
        ext = file.filename.rsplit(".", 1)[-1].lower()
        return f"{folder}/stored.{ext}"

    monkeypatch.setattr(tasks_router.storage_service, "upload_file", fake_upload)
    return captured


def _upload(client, task_id, filename, content):
    return client.post(
        f"/api/v1/tasks/{task_id}/evidence",
        files={"file": (filename, io.BytesIO(content), "application/octet-stream")},
    )


def test_endpoint_photo_is_stored_as_smaller_webp(world, captured_storage):
    raw = _photo_jpeg()
    resp = _upload(world, TASK_ID, "photo.jpg", raw)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["file_name"] == "photo.jpg"  # display name keeps the original
    assert body["file_path"].endswith(".webp")
    assert captured_storage["content_type"] == "image/webp"
    stored = captured_storage["bytes"]
    assert len(stored) < len(raw)
    assert body["file_hash"] == hashlib.sha256(stored).hexdigest()
    with Image.open(io.BytesIO(stored)) as img:
        assert img.format == "WEBP"
        assert max(img.size) == 1920


def test_endpoint_pdf_is_stored_byte_identical(world, captured_storage):
    raw = _minimal_pdf()
    resp = _upload(world, TASK_ID, "report.pdf", raw)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["file_name"] == "report.pdf"
    assert body["file_path"].endswith(".pdf")
    assert captured_storage["content_type"] == "application/pdf"
    assert captured_storage["bytes"] == raw
    assert body["file_hash"] == hashlib.sha256(raw).hexdigest()


def test_endpoint_garbage_jpg_rejected_exactly_as_before(world, captured_storage):
    resp = _upload(world, TASK_ID, "fake.jpg", b"not an image at all" * 100)
    assert resp.status_code == 415
    assert captured_storage == {}


def test_endpoint_oversized_file_rejected_exactly_as_before(world, captured_storage):
    big = b"%PDF-1.4\n" + b"x" * (10 * 1024 * 1024)
    resp = _upload(world, TASK_ID, "big.pdf", big)
    assert resp.status_code == 413
    assert captured_storage == {}


def test_endpoint_corrupt_jpeg_with_valid_header_is_rejected(world, captured_storage):
    raw = _photo_jpeg(800, 600)
    resp = _upload(world, TASK_ID, "broken.jpg", raw[: len(raw) // 2])
    assert resp.status_code == 400
    assert captured_storage == {}


def test_endpoint_text_screenshot_is_stored_as_webp_within_cap(world, captured_storage):
    raw = _text_screenshot_png()
    resp = _upload(world, TASK_ID, "screenshot.png", raw)
    assert resp.status_code == 200, resp.text
    stored = captured_storage["bytes"]
    assert captured_storage["content_type"] == "image/webp"
    with Image.open(io.BytesIO(stored)) as img:
        assert img.format == "WEBP"
        assert img.size == (1920, 1080)
