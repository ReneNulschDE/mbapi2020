"""Exchange of the picture key and fetching the encrypted pictures."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Coroutine
import io
import logging
import os
import tarfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from aiohttp import ClientError, ClientResponseError
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from custom_components.mbapi2020 import image, pictures as module
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import CONF_FETCH_PICTURES
from custom_components.mbapi2020.pictures import PictureFetcher, PictureType, public_key_pem
from homeassistant.exceptions import HomeAssistantError

from .conftest import SYNTH_VIN, FakeConfigEntry, make_client

INTERIOR = PictureType.INTERIOR
EXTERIOR = PictureType.EXTERIOR
JPEG = b"\xff\xd8\xff\xe0 picture "
PHONE = public_key_pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))


def http_error(status: int) -> ClientError:
    """Return an error the way WebApi raises it."""
    error = ClientError()
    error.__cause__ = ClientResponseError(SimpleNamespace(real_url="x"), (), status=status)  # type: ignore[arg-type]
    return error


def encrypt(aes_key: bytes, content: bytes, iv_length: int = 16) -> tuple[bytes, bytes, bytes]:
    """Return IV, tag and the encrypted image."""
    iv = os.urandom(iv_length)
    sealed = AESGCM(aes_key).encrypt(iv, content, None)
    return iv, sealed[-16:], sealed[:-16]


class Mercedes:
    """The server and the car: encrypts pictures for the key that is registered."""

    def __init__(self, key: str | None = PHONE) -> None:
        """Start with the key of the phone."""
        self.key = key
        self.keys: list[str] = []
        self.images: dict[str, dict[str, Any]] = {}
        self.files: dict[str, bytes] = {}
        self.fail_get = self.fail_set = False
        self.count = 0
        # Key the car keeps using whatever is registered
        self.car_key: str | None = None

    def take(self, picture_type: PictureType, names: tuple[str, ...] = ("front.jpg", "left.jpg")) -> None:
        """Take a picture and upload it."""
        self.count += 1
        aes_key = os.urandom(32)
        pem = self.car_key or self.key
        assert pem
        public = serialization.load_pem_public_key(pem.encode())
        sealed_key = base64.b64encode(
            public.encrypt(aes_key, padding.OAEP(padding.MGF1(hashes.SHA1()), hashes.SHA1(), None))  # type: ignore[union-attr]
        ).decode()
        url = f"https://storage.invalid/{self.count}"
        metadata = {
            "filename": f"{self.count}.tar.gz",
            "timestampCreated": f"2027-01-01T10:{self.count:02d}:00Z",
            "timestampModified": f"2027-01-01T10:{self.count:02d}:00Z",
            "url": url,
        }
        if picture_type is EXTERIOR and (earlier := self.images.get(picture_type.value)):
            # The server replaces the content of the file
            metadata |= {key: earlier[key] for key in ("filename", "timestampCreated")}
        if picture_type is INTERIOR:
            iv, tag, data = encrypt(aes_key, JPEG + b"inside")
            self.files[url] = tag + iv + data
            metadata["encryptedKey"] = sealed_key
        else:
            buffer = io.BytesIO()
            index = f"<PDD><timestamp>1</timestamp><encryptionKey>{sealed_key.rstrip('=')}</encryptionKey>"
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:

                def add(name: str, content: bytes) -> None:
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))

                for name in names:
                    iv, tag, data = encrypt(aes_key, JPEG + name.encode(), 12)
                    add(name, data)
                    index += f"<Picture><name>{name}</name><IV>{iv.hex().upper()}</IV><Tag>{tag.hex()}</Tag></Picture>"
                add(module.EXTERIOR_INDEX_FILE, (index + "</PDD>").encode())
            self.files[url] = buffer.getvalue()
        self.images[picture_type.value] = metadata

    async def get_picture_key(self, vin: str) -> dict[str, str]:
        """Return the registered key."""
        if self.fail_get:
            raise http_error(503)
        if self.key is None:
            raise http_error(404)
        return {"publicKey": self.key}

    async def set_picture_key(self, vin: str, public_key: str) -> bytes:
        """Register a key."""
        if self.fail_set:
            raise http_error(403)
        self.key = public_key
        self.keys.append(public_key)
        return b""

    async def get_monitoring_image(self, vin: str, image_type: str) -> dict[str, Any]:
        """Return the latest picture."""
        if image_type not in self.images:
            raise http_error(404)
        return dict(self.images[image_type])

    async def download_picture(self, url: str, timeout: Any, max_size: int) -> bytes:
        """Return the encrypted file."""
        return self.files[url]


class Entry(FakeConfigEntry):
    """Config entry that keeps its background tasks."""

    entry_id = "entry"

    def __init__(self, enabled: bool = True) -> None:
        """Switch the option."""
        super().__init__(options={CONF_FETCH_PICTURES: enabled})
        self.tasks: list[asyncio.Task[None]] = []

    def async_create_background_task(self, hass: Any, target: Coroutine[Any, Any, None], name: str) -> None:
        """Start a task."""
        self.tasks.append(asyncio.create_task(target))


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the storage and shorten the waiting times."""
    saved: dict[str, Any] = {}

    class FakeStore:
        def __init__(self, hass: Any, version: int, key: str, **_: Any) -> None:
            self.key = key

        async def async_load(self) -> Any:
            return saved.get(self.key)

        async def async_save(self, data: dict[str, Any]) -> None:
            saved[self.key] = {**data, "former_keys": dict(data["former_keys"])}

    monkeypatch.setattr(module, "Store", FakeStore)
    monkeypatch.setattr(module, "POLL_INTERVAL", 0)
    monkeypatch.setattr(module, "POLL_TIMEOUT", 0.3)
    monkeypatch.setattr(module, "RESTORE_RETRY_DELAY", 0)
    return saved


async def start(server: Mercedes, entry: Entry) -> PictureFetcher:
    """Return a fetcher after the start of Home Assistant."""

    async def run(func: Any, *args: Any) -> Any:
        return func(*args)

    fetcher = PictureFetcher(SimpleNamespace(async_add_executor_job=run), entry, server)  # type: ignore[arg-type]
    await fetcher.async_setup()
    await fetcher.async_resume([SYNTH_VIN])
    return fetcher


def former_keys(disk: dict[str, Any]) -> dict[str, str]:
    """Return the keys that wait for being put back."""
    return disk[module.storage_key("entry")]["former_keys"]


@pytest.mark.parametrize(
    ("picture_type", "expected"),
    [(INTERIOR, [JPEG + b"inside"]), (EXTERIOR, [JPEG + b"front.jpg", JPEG + b"left.jpg"])],
)
def test_picture_arrives_and_the_key_of_the_phone_returns(
    disk: dict[str, Any], picture_type: PictureType, expected: list[bytes]
) -> None:
    """The car gets our key for the picture, and the one of the phone back afterwards."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        server.take(picture_type)  # an older one, for the phone
        fetcher = await start(server, entry)
        assert fetcher.pictures(SYNTH_VIN, picture_type) == []
        calls: list[int] = []
        fetcher.async_add_listener(SYNTH_VIN, picture_type, lambda: calls.append(1))

        async def command() -> None:
            assert server.key != PHONE
            assert former_keys(disk) == {SYNTH_VIN: PHONE}
            server.take(picture_type)

        await fetcher.async_take_picture(SYNTH_VIN, picture_type, command)
        await asyncio.gather(*entry.tasks)

        result = fetcher.pictures(SYNTH_VIN, picture_type)
        assert [picture.content for picture in result] == expected
        assert {picture.content_type for picture in result} == {"image/jpeg"}
        assert {picture.taken_at.minute for picture in result} == {2}
        assert calls == [1]
        assert server.key == PHONE
        assert former_keys(disk) == {}

    asyncio.run(scenario())


def test_failed_command_returns_the_key(disk: dict[str, Any]) -> None:
    """Without a command there is no picture to wait for."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        with pytest.raises(HomeAssistantError, match="socket"):
            await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, AsyncMock(side_effect=HomeAssistantError("socket")))
        assert server.key == PHONE
        assert not entry.tasks

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["fail_get", "fail_set"])
def test_no_command_without_the_key(disk: dict[str, Any], failure: str) -> None:
    """A picture nobody here can open is not requested."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        setattr(server, failure, True)
        command = AsyncMock()
        with pytest.raises(HomeAssistantError, match="did not accept the key"):
            await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        command.assert_not_awaited()
        assert server.key == PHONE

    asyncio.run(scenario())


def test_missing_picture_returns_the_key(disk: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    """A car without a connection does not block the phone for good."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, AsyncMock())
        await asyncio.gather(*entry.tasks)
        assert server.key == PHONE

    asyncio.run(scenario())
    assert "the car did not send one" in caplog.text
    assert SYNTH_VIN not in caplog.text


def test_picture_for_the_phone_is_reported(disk: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    """A car that still uses the former key is named as the reason."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        server.car_key = PHONE
        fetcher = await start(server, entry)

        async def command() -> None:
            server.take(INTERIOR)

        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        await asyncio.gather(*entry.tasks)
        assert fetcher.pictures(SYNTH_VIN, INTERIOR) == []
        assert server.key == PHONE

    asyncio.run(scenario())
    assert "only readable in the app" in caplog.text


def test_both_pictures_at_once(disk: dict[str, Any]) -> None:
    """The key returns after the last picture, not after the first."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)

        async def inside() -> None:
            server.take(INTERIOR)

        await fetcher.async_take_picture(SYNTH_VIN, EXTERIOR, AsyncMock())
        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, inside)
        await entry.tasks[1]
        assert server.key != PHONE
        server.take(EXTERIOR)
        await entry.tasks[0]
        assert fetcher.pictures(SYNTH_VIN, EXTERIOR)
        assert fetcher.pictures(SYNTH_VIN, INTERIOR)
        assert server.key == PHONE
        assert len(server.keys) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [True, False])
def test_restart_in_between_returns_the_key(disk: dict[str, Any], enabled: bool) -> None:
    """The next start puts the key back, also after the option was switched off."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, AsyncMock())
        entry.tasks[0].cancel()
        await asyncio.gather(*entry.tasks, return_exceptions=True)
        assert server.key != PHONE

        server.take(INTERIOR)
        fetcher = await start(server, Entry(enabled))
        assert server.key == PHONE
        assert former_keys(disk) == {}
        # The picture that arrived meanwhile is still readable
        assert bool(fetcher.pictures(SYNTH_VIN, INTERIOR)) is enabled

    asyncio.run(scenario())


def test_key_of_the_app_is_not_overwritten(disk: dict[str, Any]) -> None:
    """Opening the snapshots in the app puts its key in place, which stays."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)

        async def command() -> None:
            server.take(INTERIOR)
            server.key = "new phone"

        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        await asyncio.gather(*entry.tasks)
        assert server.key == "new phone"
        assert former_keys(disk) == {}

    asyncio.run(scenario())


def test_failed_restore_is_kept(disk: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    """The key stays stored until it is back in place."""

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)

        async def command() -> None:
            server.take(INTERIOR)
            server.fail_set = True

        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        await asyncio.gather(*entry.tasks)
        assert former_keys(disk) == {SYNTH_VIN: PHONE}
        server.fail_set = False
        await start(server, Entry())
        assert server.key == PHONE

    asyncio.run(scenario())
    assert "could not be put back" in caplog.text


def test_car_without_a_key(disk: dict[str, Any]) -> None:
    """Nobody used the app so far, there is nothing to put back."""

    async def scenario() -> None:
        server, entry = Mercedes(None), Entry()
        fetcher = await start(server, entry)

        async def command() -> None:
            server.take(INTERIOR)

        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        await asyncio.gather(*entry.tasks)
        assert fetcher.pictures(SYNTH_VIN, INTERIOR)
        assert len(server.keys) == 1

    asyncio.run(scenario())


def test_switched_off_touches_nothing(disk: dict[str, Any]) -> None:
    """Without the option no key is created or sent."""
    server = Mercedes()
    asyncio.run(start(server, Entry(False)))
    assert disk == {}
    assert server.keys == []


def test_damaged_picture_does_not_hide_the_others(disk: dict[str, Any]) -> None:
    """The index can name a file that is missing in the archive."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server = Mercedes(public_key_pem(key))
    server.take(EXTERIOR, ("a.jpg", "b.jpg"))
    data = server.files["https://storage.invalid/1"]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data)) as source, tarfile.open(fileobj=buffer, mode="w:gz") as target:
        for member in source.getmembers():
            if member.name != "a.jpg":
                target.addfile(member, source.extractfile(member))
    result = module.decrypt_exterior(key, buffer.getvalue(), module.dt_util.utcnow())
    assert [picture.name for picture in result] == ["b.jpg"]


def test_secrets_stay_out_of_the_log(disk: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    """Neither the address nor the VIN is logged when a download fails."""
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        server.download_picture = AsyncMock(side_effect=ClientError("https://storage.invalid/secret"))  # type: ignore[method-assign]

        async def command() -> None:
            server.take(INTERIOR)

        await fetcher.async_take_picture(SYNTH_VIN, INTERIOR, command)
        await asyncio.gather(*entry.tasks)
        assert server.key == PHONE

    asyncio.run(scenario())
    assert "the download failed" in caplog.text
    assert "storage.invalid" not in caplog.text
    assert SYNTH_VIN not in caplog.text


def test_client_uses_the_fetcher() -> None:
    """The command of the client goes through the fetcher while the option is on."""
    client = make_client()
    car = Car(SYNTH_VIN)
    car.features = {"INTERIOR_MONITORING_TAKE_PICTURE": True}
    client.cars[SYNTH_VIN] = car
    client.execute_car_command = AsyncMock()
    client.pictures = SimpleNamespace(async_take_picture=AsyncMock())  # type: ignore[assignment]
    asyncio.run(client.interior_monitoring_take_picture(SYNTH_VIN))

    vin, picture_type, send = client.pictures.async_take_picture.await_args.args
    assert (vin, picture_type) == (SYNTH_VIN, INTERIOR)
    client.execute_car_command.assert_not_awaited()
    asyncio.run(send())
    client.execute_car_command.assert_awaited_once()


def test_image_entity_shows_the_picture(disk: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Each camera has an entity, a new time makes the frontend load its picture."""
    monkeypatch.setattr(image.ImageEntity, "__init__", lambda self, hass: None)

    async def scenario() -> None:
        server, entry = Mercedes(), Entry()
        fetcher = await start(server, entry)
        client = make_client()
        client.cars[SYNTH_VIN] = Car(SYNTH_VIN)
        client.pictures = fetcher
        coordinator = SimpleNamespace(hass=None, client=client, config_entry=entry, last_update_success=True)
        images = [image.MercedesMEImage(item, SYNTH_VIN, coordinator) for item in image.IMAGE_DESCRIPTIONS]  # type: ignore[arg-type]
        assert [await item.async_image() for item in images] == [None] * 5

        async def command() -> None:
            server.take(EXTERIOR)

        await fetcher.async_take_picture(SYNTH_VIN, EXTERIOR, command)
        await asyncio.gather(*entry.tasks)
        for item in images:
            item._mercedes_me_update()
        assert [await item.async_image() for item in images] == [
            None,
            JPEG + b"front.jpg",
            None,
            None,
            JPEG + b"left.jpg",
        ]
        assert images[1].image_last_updated == module.dt_util.parse_datetime("2027-01-01T10:01:00Z")
        assert images[1].content_type == "image/jpeg"
        assert images[1].extra_state_attributes["file"] == "front.jpg"

    asyncio.run(scenario())


def test_unreadable_key_is_not_a_foreign_key() -> None:
    """A key with a broken format says nothing about who it is for."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(module.PictureError, match="not readable") as raised:
        module._decrypt_aes_key(key, "A")
    assert not isinstance(raised.value, module.PictureKeyError)
