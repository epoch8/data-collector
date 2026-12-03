"""АИС «Монолит»: вход OpenID Connect (Authorization Code + PKCE S256) и клиент API v2.

Публичный клиент: секрета нет, защищает PKCE. Токены живут только в Django-сессии
пользователя UI; в логи и ответы клиенту не попадают.

Поток:
1. ``begin_authorization`` — генерирует state / nonce / code_verifier, кладёт их в сессию,
   возвращает URL страницы авторизации Монолита.
2. Монолит редиректит на ``redirect_uri`` (``/ui/monolit/callback/``) с ``code`` и ``state``.
3. ``complete_authorization`` — сверяет state, меняет code на токен (POST form-urlencoded).
4. ``api_request`` и обёртки — запросы с ``Authorization: Bearer <access_token>``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.urls import reverse

from .monolit_protocol import MonolitPhotoFile

logger = logging.getLogger(__name__)

SCOPE = "openid measurements"
SESSION_PENDING_KEY = "monolit_oidc_pending"
SESSION_TOKEN_KEY = "monolit_token"

_PENDING_TTL_SEC = 600  # сколько живёт незавершённый вход
_PENDING_MAX = 5  # несколько вкладок одновременно
_EXPIRY_SKEW_SEC = 30  # обновляем токен чуть раньше истечения
_DEFAULT_EXPIRES_IN = 900  # 15 минут по документации
_DISCOVERY_TTL_SEC = 3600


class MonolitError(Exception):
    def __init__(self, message: str, *, status: int | None = None, data: Any = None):
        super().__init__(message)
        self.status = status
        self.data = data


class MonolitAuthRequired(MonolitError):
    """Нет действующего токена: пользователю нужно войти в Монолит."""


@dataclass
class MonolitResponse:
    status: int
    data: Any  # JSON или None
    raw: str = ""  # тело ответа как текст (для отладки, если это не JSON)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


# --- HTTP ---------------------------------------------------------------------


def _timeout() -> float:
    return float(getattr(settings, "MONOLIT_HTTP_TIMEOUT_SEC", 30))


def _http(
    method: str,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as resp:  # noqa: S310 — URL из settings
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        # Без URL с параметрами: в query могут быть данные пользователя.
        logger.warning("Monolit %s %s: %s", method, urllib.parse.urlsplit(url).path, e)
        raise MonolitError(f"АИС «Монолит» недоступна: {e}") from e


def _parse_json(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


# --- Discovery ----------------------------------------------------------------

_discovery_cache: dict[str, Any] = {"url": "", "at": 0.0, "doc": None}


def discovery() -> dict[str, Any]:
    """Документ обнаружения OIDC (кэш на час в памяти процесса)."""
    url = settings.MONOLIT_OIDC_DISCOVERY_URL
    now = time.monotonic()
    cache = _discovery_cache
    if cache["doc"] and cache["url"] == url and now - cache["at"] < _DISCOVERY_TTL_SEC:
        return cache["doc"]
    status, body = _http("GET", url, headers={"Accept": "application/json"})
    doc = _parse_json(body)
    if status != 200 or not isinstance(doc, dict):
        raise MonolitError(f"Документ обнаружения OIDC: HTTP {status}", status=status)
    for key in ("authorization_endpoint", "token_endpoint"):
        if not doc.get(key):
            raise MonolitError(f"В документе обнаружения нет {key}")
    cache.update(url=url, at=now, doc=doc)
    return doc


# --- PKCE / redirect_uri ------------------------------------------------------


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_pkce_pair() -> tuple[str, str]:
    """(code_verifier, code_challenge) для метода S256 (RFC 7636)."""
    verifier = _b64url(secrets.token_bytes(32))  # 43 символа
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def get_redirect_uri(request) -> str:
    """redirect_uri: из настроек (должен побайтно совпадать с зарегистрированным) или по запросу."""
    configured = (getattr(settings, "MONOLIT_REDIRECT_URI", "") or "").strip()
    if configured:
        return configured
    return request.build_absolute_uri(reverse("ui_monolit_callback"))


# --- Authorization Code flow ----------------------------------------------------


def _pending(request) -> dict[str, dict[str, Any]]:
    raw = request.session.get(SESSION_PENDING_KEY)
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    return {
        k: v
        for k, v in raw.items()
        if isinstance(v, dict) and now - float(v.get("at") or 0) < _PENDING_TTL_SEC
    }


def begin_authorization(request, next_url: str = "") -> str:
    """Подготовить вход и вернуть URL страницы авторизации Монолита."""
    endpoint = discovery()["authorization_endpoint"]
    verifier, challenge = make_pkce_pair()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    redirect_uri = get_redirect_uri(request)

    pending = _pending(request)
    while len(pending) >= _PENDING_MAX:
        oldest = min(pending, key=lambda k: pending[k].get("at") or 0)
        pending.pop(oldest)
    pending[state] = {
        "verifier": verifier,
        "nonce": nonce,
        "redirect_uri": redirect_uri,
        "next": next_url or "",
        "at": time.time(),
    }
    request.session[SESSION_PENDING_KEY] = pending

    params = {
        "response_type": "code",
        "client_id": settings.MONOLIT_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    sep = "&" if "?" in endpoint else "?"
    return endpoint + sep + urllib.parse.urlencode(params)


def complete_authorization(request, *, state: str, code: str) -> str:
    """Проверить state, обменять code на токен. Возвращает next_url из начала входа."""
    pending = _pending(request)
    entry = pending.pop(state, None) if state else None
    request.session[SESSION_PENDING_KEY] = pending
    if entry is None:
        raise MonolitError("Неверный или устаревший state: начните вход заново.")
    if not code:
        raise MonolitError("Монолит не вернул code.")
    token = _token_request(
        {
            "grant_type": "authorization_code",
            "client_id": settings.MONOLIT_CLIENT_ID,
            "redirect_uri": entry["redirect_uri"],
            "code": code,
            "code_verifier": entry["verifier"],
        }
    )
    _store_token(request, token)
    return entry.get("next") or ""


def _token_request(form: dict[str, str]) -> dict[str, Any]:
    status, body = _http(
        "POST",
        discovery()["token_endpoint"],
        data=urllib.parse.urlencode(form).encode("ascii"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    data = _parse_json(body)
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        # Только код и описание ошибки — тело ответа может содержать секреты.
        err = ""
        if isinstance(data, dict):
            err = " ".join(
                str(data.get(k)) for k in ("error", "error_description") if data.get(k)
            )
        raise MonolitError(
            f"Токен Монолита ({form.get('grant_type')}): HTTP {status} {err}".strip(),
            status=status,
        )
    return data


def _store_token(request, token: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
    try:
        expires_in = int(token.get("expires_in") or _DEFAULT_EXPIRES_IN)
    except (TypeError, ValueError):
        expires_in = _DEFAULT_EXPIRES_IN
    refresh = token.get("refresh_token") or (previous or {}).get("refresh_token") or ""
    request.session[SESSION_TOKEN_KEY] = {
        "access_token": token["access_token"],
        "refresh_token": refresh,
        "expires_at": time.time() + expires_in,
        "scope": token.get("scope") or "",
    }


def clear_token(request) -> None:
    request.session.pop(SESSION_TOKEN_KEY, None)


def token_status(request, *, include_token: bool = False) -> dict[str, Any]:
    tok = request.session.get(SESSION_TOKEN_KEY)
    if not isinstance(tok, dict) or not tok.get("access_token"):
        return {"connected": False}
    left = int(float(tok.get("expires_at") or 0) - time.time())
    out: dict[str, Any] = {
        "connected": left > 0 or bool(tok.get("refresh_token")),
        "expires_in": max(left, 0),
        "can_refresh": bool(tok.get("refresh_token")),
        "client_id": settings.MONOLIT_CLIENT_ID,
        "api_base": settings.MONOLIT_API_BASE_URL,
    }
    # Временно: токен в ответе, чтобы подставить его в Swagger / локальный запрос.
    if include_token:
        out["access_token"] = tok.get("access_token") or ""
        out["scope"] = tok.get("scope") or ""
    return out


def get_access_token(request) -> str:
    """Действующий access token; при истечении — refresh, если Монолит его выдал."""
    tok = request.session.get(SESSION_TOKEN_KEY)
    if not isinstance(tok, dict) or not tok.get("access_token"):
        raise MonolitAuthRequired("Нужно войти в АИС «Монолит».")
    if float(tok.get("expires_at") or 0) - _EXPIRY_SKEW_SEC > time.time():
        return tok["access_token"]
    if tok.get("refresh_token"):
        try:
            new = _token_request(
                {
                    "grant_type": "refresh_token",
                    "client_id": settings.MONOLIT_CLIENT_ID,
                    "refresh_token": tok["refresh_token"],
                }
            )
        except MonolitError as e:
            clear_token(request)
            raise MonolitAuthRequired("Сессия Монолита истекла, войдите снова.") from e
        _store_token(request, new, previous=tok)
        return new["access_token"]
    clear_token(request)
    raise MonolitAuthRequired("Сессия Монолита истекла, войдите снова.")


# --- API v2 -------------------------------------------------------------------


def api_url(path: str, params: dict[str, Any] | None = None) -> str:
    base = settings.MONOLIT_API_BASE_URL.rstrip("/") + "/"
    url = urllib.parse.urljoin(base, path.lstrip("/"))
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        url += "?" + urllib.parse.urlencode(clean)
    return url


def api_request(
    request,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: bytes | None = None,
    content_type: str | None = None,
) -> MonolitResponse:
    """Запрос к API v2 с Bearer-токеном пользователя. 401 → MonolitAuthRequired."""
    headers = {
        "Authorization": f"Bearer {get_access_token(request)}",
        "Accept": "application/json",
    }
    if content_type:
        headers["Content-Type"] = content_type
    status, raw = _http(method, api_url(path, params), data=body, headers=headers)
    if status == 401:
        clear_token(request)
        raise MonolitAuthRequired("АИС «Монолит» отклонила токен, войдите снова.", status=401)
    text = raw.decode("utf-8", "replace")
    return MonolitResponse(status=status, data=_parse_json(raw), raw=text[:8000])


def get_me(request) -> MonolitResponse:
    return api_request(request, "GET", "me/")


def lookup_animal(
    request, *, farm_id: int, tag: str, label_type_id: int | None = None
) -> MonolitResponse:
    return api_request(
        request,
        "GET",
        "animals/lookup/",
        params={"farm_id": farm_id, "tag": tag, "label_type_id": label_type_id},
    )


def get_protocol_receipt(request, external_id: str) -> MonolitResponse:
    return api_request(request, "GET", f"protocols/{urllib.parse.quote(external_id)}/")


def encode_multipart(
    fields: list[tuple[str, str]], files: list[MonolitPhotoFile]
) -> tuple[bytes, str]:
    """multipart/form-data: текстовые поля + файлы (имя части = view)."""
    boundary = "----dc-monolit-" + secrets.token_hex(16)
    out: list[bytes] = []
    for name, value in fields:
        out.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            ).encode("utf-8")
        )
        out.append(value.encode("utf-8"))
        out.append(b"\r\n")
    for f in files:
        out.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{f.view}"; filename="{f.filename}"\r\n'
                f"Content-Type: {f.content_type}\r\n\r\n"
            ).encode("utf-8")
        )
        out.append(f.data)
        out.append(b"\r\n")
    out.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def submit_protocol(
    request, payload: dict[str, Any], photos: list[MonolitPhotoFile]
) -> MonolitResponse:
    """POST protocols/: 201 — принят, 200 — точный повтор (прежняя квитанция)."""
    body, ctype = encode_multipart(
        [("protocol", json.dumps(payload, ensure_ascii=False))], photos
    )
    return api_request(request, "POST", "protocols/", body=body, content_type=ctype)
