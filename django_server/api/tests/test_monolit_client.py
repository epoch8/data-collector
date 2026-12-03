"""OIDC (PKCE S256) и клиент API v2 АИС «Монолит» — без сети, _http замокан."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.parse
from types import SimpleNamespace
from unittest import mock

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from api import monolit_client as mc
from api.monolit_protocol import MonolitPhotoFile
from api.protocol_service import ProtocolDraft

DISCOVERY = {
    "issuer": "https://m.test/integrations/auth",
    "authorization_endpoint": "https://m.test/integrations/auth/authorize/",
    "token_endpoint": "https://m.test/integrations/auth/token/",
}
SETTINGS = dict(
    MONOLIT_OIDC_DISCOVERY_URL="https://m.test/integrations/auth/.well-known/openid-configuration",
    MONOLIT_API_BASE_URL="https://m.test/api/v2/measurements/",
    MONOLIT_CLIENT_ID="monolit-field-measurements",
    MONOLIT_REDIRECT_URI="https://dc.test/ui/monolit/callback/",
)


def _resp(status: int, payload) -> tuple[int, bytes]:
    return status, json.dumps(payload).encode()


class FakeMonolit:
    """Минимальный сервер: discovery, token, API."""

    def __init__(self):
        self.calls: list[tuple[str, str, bytes | None, dict]] = []
        self.token_responses: list[tuple[int, bytes]] = []
        self.api_responses: list[tuple[int, bytes]] = []

    def __call__(self, method, url, *, data=None, headers=None):
        self.calls.append((method, url, data, headers or {}))
        if url == SETTINGS["MONOLIT_OIDC_DISCOVERY_URL"]:
            return _resp(200, DISCOVERY)
        if url == DISCOVERY["token_endpoint"]:
            return self.token_responses.pop(0)
        return self.api_responses.pop(0)


@override_settings(**SETTINGS)
class MonolitOidcTests(SimpleTestCase):
    def setUp(self):
        mc._discovery_cache.update(url="", at=0.0, doc=None)
        self.fake = FakeMonolit()
        patcher = mock.patch.object(mc, "_http", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.request = RequestFactory().get("/ui/")
        self.request.session = SessionStore()

    def _login(self, token: dict | None = None) -> None:
        url = mc.begin_authorization(self.request, "/ui/projects/p/packages/x/")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        self.fake.token_responses.append(
            _resp(200, token or {"access_token": "AT1", "token_type": "Bearer", "expires_in": 900})
        )
        mc.complete_authorization(self.request, state=state, code="CODE")

    def test_pkce_s256(self):
        verifier, challenge = mc.make_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        self.assertEqual(challenge, expected.decode())

    def test_authorize_url_params(self):
        url = mc.begin_authorization(self.request, "/back/")
        parts = urllib.parse.urlsplit(url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", DISCOVERY["authorization_endpoint"])
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["client_id"], "monolit-field-measurements")
        self.assertEqual(q["redirect_uri"], "https://dc.test/ui/monolit/callback/")
        self.assertEqual(q["scope"], "openid measurements")
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertTrue(q["state"] and q["nonce"] and q["code_challenge"])
        pending = self.request.session[mc.SESSION_PENDING_KEY][q["state"]]
        self.assertEqual(pending["next"], "/back/")

    def test_code_exchange_form(self):
        url = mc.begin_authorization(self.request, "/back/")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        state, challenge = q["state"][0], q["code_challenge"][0]
        self.fake.token_responses.append(_resp(200, {"access_token": "AT1", "expires_in": 900}))

        next_url = mc.complete_authorization(self.request, state=state, code="CODE")

        self.assertEqual(next_url, "/back/")
        method, tok_url, data, headers = self.fake.calls[-1]
        self.assertEqual((method, tok_url), ("POST", DISCOVERY["token_endpoint"]))
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        form = {k: v[0] for k, v in urllib.parse.parse_qs(data.decode()).items()}
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["code"], "CODE")
        self.assertEqual(form["redirect_uri"], "https://dc.test/ui/monolit/callback/")
        self.assertNotIn("client_secret", form)
        # verifier соответствует отправленному challenge
        derived = base64.urlsafe_b64encode(
            hashlib.sha256(form["code_verifier"].encode()).digest()
        ).rstrip(b"=").decode()
        self.assertEqual(derived, challenge)
        self.assertEqual(mc.get_access_token(self.request), "AT1")
        # state одноразовый
        with self.assertRaises(mc.MonolitError):
            mc.complete_authorization(self.request, state=state, code="CODE")

    def test_wrong_state_rejected(self):
        mc.begin_authorization(self.request)
        with self.assertRaises(mc.MonolitError):
            mc.complete_authorization(self.request, state="forged", code="CODE")
        self.assertNotIn(mc.SESSION_TOKEN_KEY, self.request.session)

    def test_token_error_does_not_leak_body(self):
        url = mc.begin_authorization(self.request)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        self.fake.token_responses.append(_resp(400, {"error": "invalid_grant", "secret": "X"}))
        with self.assertRaises(mc.MonolitError) as ctx:
            mc.complete_authorization(self.request, state=state, code="CODE")
        self.assertIn("invalid_grant", str(ctx.exception))
        self.assertNotIn("X", str(ctx.exception).replace("HTTP", ""))

    def test_no_token_requires_auth(self):
        with self.assertRaises(mc.MonolitAuthRequired):
            mc.get_access_token(self.request)

    def test_expired_without_refresh_requires_auth(self):
        self._login()
        self.request.session[mc.SESSION_TOKEN_KEY]["expires_at"] = time.time() - 1
        with self.assertRaises(mc.MonolitAuthRequired):
            mc.get_access_token(self.request)
        self.assertNotIn(mc.SESSION_TOKEN_KEY, self.request.session)

    def test_expired_with_refresh(self):
        self._login({"access_token": "AT1", "refresh_token": "RT1", "expires_in": 900})
        self.request.session[mc.SESSION_TOKEN_KEY]["expires_at"] = time.time() - 1
        self.fake.token_responses.append(_resp(200, {"access_token": "AT2", "expires_in": 900}))
        self.assertEqual(mc.get_access_token(self.request), "AT2")
        form = urllib.parse.parse_qs(self.fake.calls[-1][2].decode())
        self.assertEqual(form["grant_type"], ["refresh_token"])
        self.assertEqual(form["refresh_token"], ["RT1"])
        # refresh_token сохранился, если Монолит не прислал новый
        self.assertEqual(self.request.session[mc.SESSION_TOKEN_KEY]["refresh_token"], "RT1")

    def test_api_uses_bearer_and_401_clears(self):
        self._login()
        self.fake.api_responses.append(_resp(200, {"user_id": 7, "farms": []}))
        me = mc.get_me(self.request)
        self.assertEqual(me.data["user_id"], 7)
        method, url, _, headers = self.fake.calls[-1]
        self.assertEqual((method, url), ("GET", "https://m.test/api/v2/measurements/me/"))
        self.assertEqual(headers["Authorization"], "Bearer AT1")

        self.fake.api_responses.append((401, b""))
        with self.assertRaises(mc.MonolitAuthRequired):
            mc.lookup_animal(self.request, farm_id=45, tag="00-17")
        self.assertIn("farm_id=45&tag=00-17", self.fake.calls[-1][1])
        self.assertNotIn(mc.SESSION_TOKEN_KEY, self.request.session)

    def test_submit_multipart(self):
        self._login()
        self.fake.api_responses.append(_resp(201, {"protocol_id": 1, "external_id": "u", "revision": 1}))
        photo = MonolitPhotoFile(view="left", data=b"\xff\xd8JPEG", content_type="image/jpeg", filename="left.jpg")
        resp = mc.submit_protocol(self.request, {"external_id": "u", "tag": "Ё-1"}, [photo])
        self.assertEqual(resp.status, 201)
        _, url, body, headers = self.fake.calls[-1]
        self.assertTrue(url.endswith("/protocols/"))
        ctype = headers["Content-Type"]
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="))
        boundary = ctype.split("boundary=")[1].encode()
        self.assertTrue(body.endswith(b"--" + boundary + b"--\r\n"))
        self.assertIn(b'name="protocol"\r\n\r\n{"external_id": "u", "tag": "\xd0\x81-1"}', body)
        self.assertIn(b'name="left"; filename="left.jpg"\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8JPEG', body)


@override_settings(**SETTINGS)
class MonolitViewsTests(TestCase):
    def setUp(self):
        mc._discovery_cache.update(url="", at=0.0, doc=None)
        self.fake = FakeMonolit()
        patcher = mock.patch.object(mc, "_http", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        user = get_user_model().objects.create_user("staff", password="pw", is_staff=True)
        self.client.force_login(user)

    def test_login_callback_roundtrip(self):
        resp = self.client.get("/ui/monolit/login/", {"next": "/ui/projects/"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(DISCOVERY["authorization_endpoint"]))
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(resp["Location"]).query)["state"][0]

        self.fake.token_responses.append(_resp(200, {"access_token": "AT1", "expires_in": 900}))
        resp = self.client.get("/ui/monolit/callback/", {"code": "C", "state": state})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/ui/projects/")
        status = self.client.get("/ui/monolit/status/").json()
        self.assertTrue(status["connected"])
        self.assertNotIn("access_token", json.dumps(status))

    def test_login_rejects_external_next(self):
        resp = self.client.get("/ui/monolit/login/", {"next": "https://evil.test/"})
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(resp["Location"]).query)["state"][0]
        self.fake.token_responses.append(_resp(200, {"access_token": "AT1"}))
        resp = self.client.get("/ui/monolit/callback/", {"code": "C", "state": state})
        self.assertEqual(resp["Location"], "/ui/")

    def test_callback_error_param(self):
        resp = self.client.get("/ui/monolit/callback/", {"error": "access_denied", "state": "x"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(self.client.get("/ui/monolit/status/").json()["connected"])

    def test_export_without_token_asks_login(self):
        project = SimpleNamespace(project_id="p1", name="P1", monolit_farm_id=45)
        draft = ProtocolDraft(package_id="pkg", project_id="p1", project_name="P1")
        with mock.patch("api.views_ui.get_object_or_404", return_value=project), \
             mock.patch("api.views_ui.pas.get_workspace", return_value=(
            {"manifest": {"data": {}}, "project_config": {}, "blobs": []}, None
        )), mock.patch("api.views_ui.pas.manifest_form_id", return_value="cow"), \
             mock.patch("api.protocol_service.build_protocol_draft", return_value=draft), \
             mock.patch("api.monolit_protocol.animal_tag_from_draft", return_value="22173"):
            resp = self.client.post(
                f"/ui/projects/{project.project_id}/packages/pkg/monolit/",
                HTTP_X_MONOLIT_NEXT="/ui/projects/p1/packages/pkg/",
            )
        self.assertEqual(resp.status_code, 401)
        body = resp.json()
        self.assertTrue(body["auth_required"])
        self.assertEqual(
            body["login_url"],
            "/ui/monolit/login/?next=%2Fui%2Fprojects%2Fp1%2Fpackages%2Fpkg%2F",
        )
