"""Profile avatars on S3 (Suggestions #6, Backend stage).

Storage follows the logo pipeline (branding.py): when object
storage is available, new avatars go ONLY to S3 under
``profile-avatars/<filename>``; local disk is the fallback only
when S3 is not configured/available. Reads try S3 first, then a
legacy local file — which is migrated to S3 on its first read
(local copy removed only after the S3 write succeeds). Deletes
remove from both stores. The URL contract is unchanged
(``/api/v1/account/avatars/<filename>?v=...``), so no frontend
change is needed and ``avatar_url()`` is untouched.

Route functions are called directly (the rating-test pattern);
the limiter-decorated upload/delete are reached via
``__wrapped__``. The fake S3 client is an in-memory dict with
boto3's call shapes; the local directory is a tmp_path dir
(never the repo's ``uploads/``).
"""
import asyncio
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException, UploadFile
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload, sessionmaker
from sqlalchemy.pool import StaticPool

import app.modules.departments.models  # noqa: F401
import app.modules.users.models  # noqa: F401
from app.database.base import BaseModel
from app.modules.auth import profile_router as pr
from app.modules.users.models import Role, User


def _image_bytes(image_format="PNG", size=(32, 24)):
    source = BytesIO()
    Image.new("RGB", size, color=(120, 50, 20)).save(source, format=image_format)
    return source.getvalue()


class FakeS3:
    """In-memory boto3-shaped S3 client (keys -> bytes)."""

    def __init__(self):
        self.objects = {}

    def put_object(self, *, Bucket, Key, Body, ContentType):
        self.objects[Key] = bytes(Body)
        return {"ETag": '"fake"'}

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}},
                "GetObject",
            )
        return {"Body": BytesIO(self.objects[Key])}

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)
        return {}


class FakeStorage:
    """storage_service shape: available + boto3 client + delete_file."""

    def __init__(self, s3):
        self.is_available = s3 is not None
        self.s3_client = s3
        self.bucket_name = "test-bucket"
        self._s3 = s3

    async def delete_file(self, object_name):
        if self._s3 is not None:
            self._s3.delete_object(Bucket=self.bucket_name, Key=object_name)


def _world(tmp_path, name):
    db_file = tmp_path / f"{name}.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    BaseModel.metadata.create_all(sync_engine)
    session = sessionmaker(sync_engine)()
    sa_role = Role(name="Super Admin")
    session.add(sa_role)
    session.flush()
    user = User(
        email="sa@example.test", hashed_password="x", first_name="Super",
        last_name="Admin", role_id=sa_role.id, role=sa_role,
        is_active=True, is_deleted=False,
    )
    session.add(user)
    session.commit()
    user_id = user.id
    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    return SimpleNamespace(
        factory=factory, user_id=user_id,
        local_dir=tmp_path / "avatars",
    )


async def _user(factory, user_id):
    async with factory() as db:
        return await _user_in(db, user_id)


async def _user_in(db, user_id):
    return (await db.execute(
        select(User).options(selectinload(User.role)).where(
            User.id == user_id
        )
    )).scalars().first()


def _request():
    return SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))


def _upload_file(content):
    return UploadFile(filename="photo.png", file=BytesIO(content))


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _patch_storage(monkeypatch, tmp_path):
    # Every test gets its own local dir; the storage fake is set
    # per-test via the world (see _use_fake below).
    monkeypatch.setattr(
        pr, "_avatar_directory", lambda: tmp_path / "avatars"
    )


def _use_fake(monkeypatch, s3):
    monkeypatch.setattr(pr, "storage_service", FakeStorage(s3))


def test_upload_goes_to_s3_only_when_available(tmp_path, monkeypatch):
    world = _world(tmp_path, "s3_upload")
    s3 = FakeS3()
    _use_fake(monkeypatch, s3)

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            result = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), user, db
            )
        filename = result["avatar_url"].split("/")[-1].split("?")[0]
        assert f"profile-avatars/{filename}" in s3.objects
        assert s3.objects[f"profile-avatars/{filename}"][:4] == b"RIFF"
        assert not list(world.local_dir.glob("*"))
        stored = await _user(world.factory, world.user_id)
        assert stored.avatar_path == filename

    _run(scenario())


def test_upload_falls_back_to_local_when_s3_unavailable(tmp_path, monkeypatch):
    world = _world(tmp_path, "local_upload")
    _use_fake(monkeypatch, None)

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            result = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), user, db
            )
        filename = result["avatar_url"].split("/")[-1].split("?")[0]
        assert (world.local_dir / filename).is_file()
        stored = await _user(world.factory, world.user_id)
        assert stored.avatar_path == filename

    _run(scenario())


def test_upload_s3_failure_never_lands_on_local_disk(tmp_path, monkeypatch):
    world = _world(tmp_path, "s3_fail")

    class FailingS3(FakeS3):
        def put_object(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ServiceUnavailable", "Message": "down"}},
                "PutObject",
            )

    _use_fake(monkeypatch, FailingS3())

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            with pytest.raises(Exception):
                await pr.upload_avatar.__wrapped__(
                    _request(), _upload_file(_image_bytes()), user, db
                )
        assert not list(world.local_dir.glob("*"))
        stored = await _user(world.factory, world.user_id)
        assert stored.avatar_path is None

    _run(scenario())


def test_read_from_s3_and_missing_is_404(tmp_path, monkeypatch):
    world = _world(tmp_path, "s3_read")
    s3 = FakeS3()
    _use_fake(monkeypatch, s3)

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            result = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), user, db
            )
        filename = result["avatar_url"].split("/")[-1].split("?")[0]
        fresh = await _user(world.factory, world.user_id)
        response = await pr.get_avatar(fresh)
        assert response.body[:4] == b"RIFF"
        assert response.media_type == "image/webp"
        # Another user's account-avatar read (same SA, in scope).
        viewer = await _user(world.factory, world.user_id)
        async with world.factory() as db:
            account = await pr.get_account_avatar(filename, viewer, db)
        assert account.body[:4] == b"RIFF"
        # Unknown filename 404s (no existence leak).
        async with world.factory() as db:
            with pytest.raises(HTTPException) as missing:
                await pr.get_account_avatar("a" * 32 + ".webp", viewer, db)
            assert missing.value.status_code == 404

    _run(scenario())


def test_legacy_local_avatar_migrates_on_first_read(tmp_path, monkeypatch):
    world = _world(tmp_path, "legacy")
    s3 = FakeS3()
    _use_fake(monkeypatch, s3)

    async def scenario():
        # Legacy file: written to local disk before S3, DB points at it.
        from app.modules.auth.profile_router import normalize_avatar_image
        content = normalize_avatar_image(_image_bytes())
        world.local_dir.mkdir(parents=True, exist_ok=True)
        legacy_name = "b" * 32 + ".webp"
        (world.local_dir / legacy_name).write_bytes(content)
        user = await _user(world.factory, world.user_id)
        async with world.factory() as db:
            row = await db.get(User, user.id)
            row.avatar_path = legacy_name
            await db.commit()
        # First read still displays — and migrates.
        fresh = await _user(world.factory, world.user_id)
        response = await pr.get_avatar(fresh)
        assert response.body == content
        assert f"profile-avatars/{legacy_name}" in s3.objects
        assert s3.objects[f"profile-avatars/{legacy_name}"] == content
        assert not (world.local_dir / legacy_name).exists()
        # Second read comes from S3.
        fresh = await _user(world.factory, world.user_id)
        again = await pr.get_avatar(fresh)
        assert again.body == content

    _run(scenario())


def test_delete_removes_from_both_stores(tmp_path, monkeypatch):
    world = _world(tmp_path, "delete")
    s3 = FakeS3()
    _use_fake(monkeypatch, s3)

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            result = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), user, db
            )
        filename = result["avatar_url"].split("/")[-1].split("?")[0]
        assert f"profile-avatars/{filename}" in s3.objects
        async with world.factory() as db:
            fresh = await _user_in(db, world.user_id)
            deleted = await pr.delete_avatar.__wrapped__(_request(), fresh, db)
        assert deleted == {"status": "deleted"}
        assert f"profile-avatars/{filename}" not in s3.objects
        stored = await _user(world.factory, world.user_id)
        assert stored.avatar_path is None
        # Deleting again 404s (nothing stored).
        async with world.factory() as db:
            fresh = await _user_in(db, world.user_id)
            with pytest.raises(HTTPException) as gone:
                await pr.delete_avatar.__wrapped__(_request(), fresh, db)
            assert gone.value.status_code == 404

    _run(scenario())


def test_reupload_replaces_old_avatar_in_s3(tmp_path, monkeypatch):
    world = _world(tmp_path, "replace")
    s3 = FakeS3()
    _use_fake(monkeypatch, s3)

    async def scenario():
        async with world.factory() as db:
            user = await _user_in(db, world.user_id)
            first = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), user, db
            )
        first_name = first["avatar_url"].split("/")[-1].split("?")[0]
        async with world.factory() as db:
            fresh = await _user_in(db, world.user_id)
            second = await pr.upload_avatar.__wrapped__(
                _request(), _upload_file(_image_bytes()), fresh, db
            )
        second_name = second["avatar_url"].split("/")[-1].split("?")[0]
        assert second_name != first_name
        assert f"profile-avatars/{first_name}" not in s3.objects
        assert f"profile-avatars/{second_name}" in s3.objects

    _run(scenario())
