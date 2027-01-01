"""Fetch the pictures of the interior and the exterior monitoring.

The car encrypts every picture for the one public key Mercedes keeps per car. Normally this is
the key of the phone with the Mercedes-Benz app, so nobody else can open the pictures. To get a
picture, this module puts its own key in place, lets the car take the picture, and puts the
former key back as soon as the picture has arrived. Pictures requested in the app stay readable
there, pictures requested here can only be opened here.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import io
import tarfile
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

from aiohttp import ClientError, ClientTimeout
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_FETCH_PICTURES, DOMAIN, LOGGER
from .errors import MbapiError, MBAuthError
from .helper import LogHelper as loghelper

if TYPE_CHECKING:
    from .webapi import WebApi

STORAGE_VERSION = 1

# The car wakes up, takes the picture and uploads it, which took about a minute in tests
POLL_INTERVAL = 10
POLL_TIMEOUT = 300

RESTORE_ATTEMPTS = 3
RESTORE_RETRY_DELAY = 10

DOWNLOAD_TIMEOUT = ClientTimeout(total=60)
# The pictures of all cameras together have about 1 MB
MAX_DOWNLOAD_SIZE = 50 * 1024 * 1024

EXTERIOR_INDEX_FILE = "PDDData.xml"
GCM_TAG_LENGTH = 16
GCM_IV_LENGTH = 16

CONTENT_TYPES: dict[bytes, str] = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG": "image/png",
    b"RIFF": "image/webp",
}


class PictureType(StrEnum):
    """Kind of the monitoring, in the spelling of the API."""

    INTERIOR = "INTERIOR"
    EXTERIOR = "EXTERIOR"


class PictureError(Exception):
    """A picture or a key could not be fetched or stored."""


class PictureKeyError(PictureError):
    """The picture is encrypted for another key."""


@dataclass(frozen=True)
class Picture:
    """A decrypted picture."""

    name: str
    content: bytes
    content_type: str
    taken_at: datetime


def public_key_pem(private_key: rsa.RSAPrivateKey) -> str:
    """Return the public key the way the app sends it, with the base64 part in one line."""
    der = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return f"-----BEGIN PUBLIC KEY-----\n{base64.b64encode(der).decode()}\n-----END PUBLIC KEY-----"


def _decrypt_aes_key(private_key: rsa.RSAPrivateKey, encrypted_key: str) -> bytes:
    """Decrypt the AES key of a picture. The car prescribes SHA-1 for the padding."""
    try:
        # The car leaves out the equals signs at the end, too many of them do no harm
        ciphertext = base64.b64decode(encrypted_key + "==")
    except binascii.Error as err:
        raise PictureError("The key of the picture is not readable") from err
    try:
        return private_key.decrypt(
            ciphertext,
            padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None),  # noqa: S303
        )
    except ValueError as err:
        raise PictureKeyError("The picture is encrypted for another key") from err


def _decrypt_image(aes_key: bytes, iv: bytes, tag: bytes, data: bytes) -> bytes:
    """Decrypt an image with AES-GCM."""
    try:
        return AESGCM(aes_key).decrypt(iv, data + tag, None)
    except (InvalidTag, ValueError) as err:
        raise PictureError("The picture is damaged") from err


def _content_type(content: bytes) -> str:
    """Return the content type by the first bytes of the image."""
    return next((value for start, value in CONTENT_TYPES.items() if content.startswith(start)), "image/jpeg")


def decrypt_interior(
    private_key: rsa.RSAPrivateKey, metadata: dict[str, Any], data: bytes, taken_at: datetime
) -> list[Picture]:
    """Decrypt the picture of the interior: tag, IV and image in one file, the AES key in the metadata."""
    aes_key = _decrypt_aes_key(private_key, metadata.get("encryptedKey") or "")
    start = GCM_TAG_LENGTH + GCM_IV_LENGTH
    content = _decrypt_image(aes_key, data[GCM_TAG_LENGTH:start], data[:GCM_TAG_LENGTH], data[start:])
    return [Picture(str(metadata.get("filename") or "interior"), content, _content_type(content), taken_at)]


def decrypt_exterior(private_key: rsa.RSAPrivateKey, data: bytes, taken_at: datetime) -> list[Picture]:
    """Decrypt the pictures of the surroundings: an archive with one file per camera and an index."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            files = {
                member.name.removeprefix("./"): archive.extractfile(member).read()  # type: ignore[union-attr]
                for member in archive.getmembers()
                if member.isfile()
            }
        index = ET.fromstring(files[EXTERIOR_INDEX_FILE])  # noqa: S314 - current versions of expat limit entities
    except (tarfile.TarError, EOFError, OSError, KeyError, ET.ParseError) as err:
        raise PictureError("The archive with the pictures is not readable") from err

    def _text(element: ET.Element, tag: str) -> str:
        return next((item.text or "" for item in element.iter() if item.tag.rpartition("}")[2] == tag), "").strip()

    aes_key = _decrypt_aes_key(private_key, _text(index, "encryptionKey"))
    pictures: list[Picture] = []
    for item in index.iter():
        if item.tag.rpartition("}")[2] != "Picture":
            continue
        name = _text(item, "name")
        try:
            iv, tag = binascii.unhexlify(_text(item, "IV")), binascii.unhexlify(_text(item, "Tag"))
            content = _decrypt_image(aes_key, iv, tag, files[name])
        except (KeyError, binascii.Error, PictureError) as err:
            # One damaged picture must not hide the others
            LOGGER.warning("Picture %s can't be opened: %s", name, type(err).__name__)
            continue
        pictures.append(Picture(name, content, _content_type(content), taken_at))
    if not pictures:
        raise PictureError("The archive has no readable picture")
    return pictures


def _status(err: BaseException) -> int | None:
    """Return the HTTP status of a failed request, WebApi wraps the original error."""
    return getattr(err, "status", None) or getattr(err.__cause__, "status", None)


class PictureFetcher:
    """Exchange the key of a car around a picture command and fetch the result."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, webapi: WebApi) -> None:
        """Initialize the fetcher, async_setup() has to follow."""
        self._hass = hass
        self._config_entry = config_entry
        self._webapi = webapi
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, storage_key(config_entry.entry_id), private=True, atomic_writes=True
        )
        # Keys that have to be put back, by VIN. Stored, so a restart in between does not lose them
        self._former_keys: dict[str, str] = {}
        self._private_key: rsa.RSAPrivateKey | None = None
        self._public_key = ""
        self._lock = asyncio.Lock()
        self._running: Counter[str] = Counter()
        self._pictures: dict[tuple[str, PictureType], list[Picture]] = {}
        self._listeners: dict[tuple[str, PictureType], list[CALLBACK_TYPE]] = {}

    @property
    def enabled(self) -> bool:
        """Return whether the user switched the pictures on."""
        return self._config_entry.options.get(CONF_FETCH_PICTURES, False) is True

    async def async_setup(self) -> None:
        """Load the key, create it on the first start."""
        stored = await self._store.async_load() or {}
        self._former_keys = dict(stored.get("former_keys", {}))
        if not (pem := stored.get("private_key")) and not self.enabled:
            return
        self._private_key = await self._hass.async_add_executor_job(self._load_or_create_key, pem)
        self._public_key = public_key_pem(self._private_key)
        if not pem:
            await self._async_save()

    @staticmethod
    def _load_or_create_key(pem: str | None) -> rsa.RSAPrivateKey:
        if pem is None:
            return rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key = serialization.load_pem_private_key(pem.encode(), password=None)
        assert isinstance(key, rsa.RSAPrivateKey)
        return key

    async def _async_save(self) -> None:
        """Save the keys."""
        assert self._private_key
        pem = self._private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        await self._store.async_save({"private_key": pem, "former_keys": self._former_keys})

    async def async_resume(self, vins: list[str]) -> None:
        """Put back keys a restart left behind and load the pictures that are still on the server."""
        for vin in list(self._former_keys):
            async with self._lock:
                if not self._running[vin]:
                    await self._async_restore_key(vin)
        if not self.enabled:
            return
        for vin in vins:
            for picture_type in PictureType:
                try:
                    if metadata := await self._async_metadata(vin, picture_type):
                        self._publish(vin, picture_type, await self._async_download(picture_type, metadata))
                except PictureError as err:
                    # Usually a picture that was requested in the app
                    LOGGER.debug("No %s picture for %s: %s", picture_type, loghelper.Mask_VIN(vin), err)

    def pictures(self, vin: str, picture_type: PictureType) -> list[Picture]:
        """Return the latest pictures."""
        return self._pictures.get((vin, picture_type), [])

    @callback
    def async_add_listener(self, vin: str, picture_type: PictureType, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Call the listener after new pictures arrived."""
        listeners = self._listeners.setdefault((vin, picture_type), [])
        listeners.append(listener)
        return lambda: listeners.remove(listener)

    @callback
    def _publish(self, vin: str, picture_type: PictureType, pictures: list[Picture]) -> None:
        """Keep new pictures and tell the entities."""
        self._pictures[vin, picture_type] = pictures
        for listener in list(self._listeners.get((vin, picture_type), [])):
            listener()

    async def async_take_picture(self, vin: str, picture_type: PictureType, send_command: Callable[[], Any]) -> None:
        """Send the picture command with the own key in place and fetch the picture in the background."""
        try:
            async with self._lock:
                previous = await self._async_metadata(vin, picture_type)
                await self._async_register_key(vin)
                self._running[vin] += 1
        except PictureError as err:
            raise HomeAssistantError(
                f"The picture was not requested, as Mercedes did not accept the key for it: {err}",
                translation_domain=DOMAIN,
                translation_key="picture_key_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        try:
            await send_command()
        except BaseException:
            await self._async_release(vin)
            raise

        self._config_entry.async_create_background_task(
            self._hass,
            self._async_wait_for_picture(vin, picture_type, previous),
            f"mbapi2020 picture {loghelper.Mask_VIN(vin)}",
        )

    async def _async_wait_for_picture(
        self, vin: str, picture_type: PictureType, previous: dict[str, Any] | None
    ) -> None:
        """Wait for the new picture, show it and put the former key back.

        A reload or a shutdown cancels this task. The former key is stored then, and
        async_resume() puts it back after the next start.
        """
        masked_vin = loghelper.Mask_VIN(vin)
        last_error: PictureError | None = None
        try:
            async with asyncio.timeout(POLL_TIMEOUT):
                while True:
                    await asyncio.sleep(POLL_INTERVAL)
                    try:
                        metadata = await self._async_metadata(vin, picture_type)
                        if metadata is None or _identity(metadata) == _identity(previous):
                            continue
                        pictures = await self._async_download(picture_type, metadata)
                    except PictureKeyError:
                        LOGGER.warning(
                            "The %s picture of %s is encrypted for another key and only readable in the app",
                            picture_type,
                            masked_vin,
                        )
                        break
                    except PictureError as err:
                        last_error = err
                        continue
                    LOGGER.debug("Received %s %s picture(s) of %s", len(pictures), picture_type, masked_vin)
                    self._publish(vin, picture_type, pictures)
                    break
        except TimeoutError:
            LOGGER.warning(
                "No %s picture of %s within %s seconds (%s)",
                picture_type,
                masked_vin,
                POLL_TIMEOUT,
                last_error or "the car did not send one",
            )
        await self._async_release(vin)

    async def _async_release(self, vin: str) -> None:
        """Put the former key back after the last running request."""
        async with self._lock:
            self._running[vin] -= 1
            if self._running[vin] <= 0:
                del self._running[vin]
                await self._async_restore_key(vin)

    async def _async_register_key(self, vin: str) -> None:
        """Put the own key in place and remember the former one."""
        current = await self._async_get_key(vin)
        if current == self._public_key:
            return
        if current:
            self._former_keys[vin] = current
            await self._async_save()
        try:
            await self._async_set_key(vin, self._public_key)
        except PictureError:
            # The answer may be lost although the key was accepted
            if not self._running[vin]:
                await self._async_restore_key(vin)
            raise

    async def _async_restore_key(self, vin: str) -> None:
        """Put the former key back, unless the app has already done it."""
        if (former := self._former_keys.get(vin)) is None:
            return
        for attempt in range(RESTORE_ATTEMPTS):
            if attempt:
                await asyncio.sleep(RESTORE_RETRY_DELAY)
            try:
                if await self._async_get_key(vin) == self._public_key:
                    await self._async_set_key(vin, former)
            except PictureError as err:
                LOGGER.debug("Putting the former key of %s back failed: %s", loghelper.Mask_VIN(vin), err)
                continue
            del self._former_keys[vin]
            await self._async_save()
            return
        LOGGER.warning(
            "The key of the app could not be put back for %s. Open the snapshots in the Mercedes-Benz app once, "
            "or restart Home Assistant",
            loghelper.Mask_VIN(vin),
        )

    async def _async_get_key(self, vin: str) -> str | None:
        """Return the public key the car uses, None if there is none."""
        try:
            answer = await self._webapi.get_picture_key(vin)
        except (ClientError, MBAuthError, MbapiError) as err:
            if _status(err) == 404:
                return None
            raise PictureError(f"reading the key failed ({_status(err) or type(err).__name__})") from err
        if not isinstance(answer, dict) or not answer.get("publicKey"):
            raise PictureError("reading the key failed (unexpected answer)")
        return answer["publicKey"]

    async def _async_set_key(self, vin: str, public_key: str) -> None:
        """Set the public key the car uses."""
        try:
            answer = await self._webapi.set_picture_key(vin, public_key)
        except (ClientError, MBAuthError, MbapiError) as err:
            raise PictureError(f"storing the key failed ({_status(err) or type(err).__name__})") from err
        if answer is None:
            raise PictureError("storing the key failed (no answer)")

    async def _async_metadata(self, vin: str, picture_type: PictureType) -> dict[str, Any] | None:
        """Return the metadata of the latest picture, None if there is none."""
        try:
            answer = await self._webapi.get_monitoring_image(vin, picture_type.value)
        except (ClientError, MBAuthError, MbapiError) as err:
            if _status(err) == 404:
                return None
            raise PictureError(f"reading the metadata failed ({_status(err) or type(err).__name__})") from err
        if answer is None:
            raise PictureError("reading the metadata failed (no answer)")
        return answer if isinstance(answer, dict) and answer.get("url") else None

    async def _async_download(self, picture_type: PictureType, metadata: dict[str, Any]) -> list[Picture]:
        """Download and decrypt the pictures of the metadata."""
        try:
            data = await self._webapi.download_picture(metadata["url"], DOWNLOAD_TIMEOUT, MAX_DOWNLOAD_SIZE)
        except (ClientError, TimeoutError, ValueError) as err:
            # The address is a secret, so it must not get into the log
            raise PictureError(f"the download failed ({_status(err) or type(err).__name__})") from None
        timestamp = None if picture_type is PictureType.INTERIOR else metadata.get("timestampModified")
        taken_at = dt_util.parse_datetime(str(timestamp or metadata.get("timestampCreated"))) or dt_util.utcnow()
        assert self._private_key
        if picture_type is PictureType.INTERIOR:
            return await self._hass.async_add_executor_job(
                decrypt_interior, self._private_key, metadata, data, taken_at
            )
        return await self._hass.async_add_executor_job(decrypt_exterior, self._private_key, data, taken_at)


def _identity(metadata: dict[str, Any] | None) -> tuple[Any, ...] | None:
    """Return what tells two pictures apart. The address is new in every answer.

    The pictures of the surroundings replace each other in the same file, which keeps
    its name and the time it was created.
    """
    keys = ("filename", "timestampCreated", "timestampModified", "md5Checksum")
    return tuple(metadata.get(key) for key in keys) if metadata else None


def storage_key(entry_id: str) -> str:
    """Return the name of the file with the keys."""
    return f"{DOMAIN}.pictures.{entry_id}"


async def async_remove_keys(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the file with the keys."""
    await Store(hass, STORAGE_VERSION, storage_key(entry_id)).async_remove()
