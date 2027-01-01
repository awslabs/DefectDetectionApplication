# Copyright 2025 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Local_Login endpoints (portal-user-manager, task 9.1).

Two unauthenticated routes on the LocalServer FastAPI backend:

- ``GET /local-auth/status`` → ``{localLoginEnabled}`` — drives the web UI
  login gate (design D8). Always available, never requires credentials.
- ``POST /local-auth/login`` ``{username, password}``:

  - Local_Login_Configuration disabled → 403 ``local login is disabled``;
    a Local_Session_Token is never issued (Requirement 9.5).
  - Enabled → ``LockoutTracker.attempt``, in which the lockout check
    (Requirement 8.10), ``verify_credentials`` against the
    Local_Credential_Cache and the count of the outcome are one step for
    an account name, without regard to case; attempts for one name take
    that step one at a time →
    on success ``issue_token`` →
    ``{token, expiresAt, role, username}`` (Requirement 8.2);
    on failure a **uniform** 401 whose status and body
    are identical whether the username exists, the password is wrong, or
    the account is locked out (Requirement 8.3).

Failed logins and lockout rejections are logged with the username only —
the submitted password never reaches a log record. The "no synchronized
accounts available" diagnostic for an empty cache (Requirement 11.3) is
logged inside ``credential_cache.verify_credentials``.

Both routes must be exempt from the ``authorize_request`` authorization
dependency; that exemption is wired where the routers are assembled
(task 9.4). This router intentionally carries no auth dependency itself.

``GET /local-auth/whoami`` (mcp-servers design §6, F8) lives on the separate
``authenticated_router``, which carries ``authorize_request``: it reports the
decision that admitted the request, ``{username, role, source, expiresAt?}``,
from ``request.state.auth_decision``. The Edge MCP child resolves its
principal through it.

``POST /local-auth/logout`` lives on ``authenticated_router`` too. It ends
the one Local_Session_Token session whose token the request carries as its
bearer credential: the token's id is recorded in ``session_revocations``
until the token's expiry, and ``authorize_request`` refuses that token from
then on, also after a restart of the backend. Other sessions of the same
account go on. The route answers 204 with no body. For a request that holds
no local session (open access, or a bearer of the Existing_Token_Auth) it
answers 204 and does nothing; a request without a valid credential, while
one is required, is answered 401 by ``authorize_request`` before the route
runs.
"""
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_403_FORBIDDEN

from endpoints.route.access_log_router import AccessLogRoute, get_api_router
from local_auth import config as local_login_config
from local_auth import credential_cache, lockout, session_tokens
from local_auth import session_revocations
from utils.auth import ANONYMOUS_DECISION, optional_oauth2_scheme

logger = logging.getLogger(__name__)

router = APIRouter(route_class=AccessLogRoute)

#: Routes that require the per-request authorization decision.
authenticated_router = get_api_router()

#: The single 401 detail used for every login failure — wrong password,
#: unknown username, disabled account, and lockout all produce a response
#: identical in status and body (Requirement 8.3).
UNIFORM_LOGIN_FAILURE_DETAIL = "invalid username or password"

#: The 403 detail returned while the Local_Login_Configuration is disabled
#: (Requirement 9.5).
LOCAL_LOGIN_DISABLED_DETAIL = "local login is disabled"


class LocalAuthStatusResponse(BaseModel):
    localLoginEnabled: bool


class LocalLoginRequest(BaseModel):
    username: str
    password: str


class LocalLoginResponse(BaseModel):
    token: str
    expiresAt: int
    role: str
    username: str


def _uniform_login_failure() -> HTTPException:
    """The one and only login-failure response (Requirement 8.3)."""
    return HTTPException(
        status_code=HTTP_401_UNAUTHORIZED, detail=UNIFORM_LOGIN_FAILURE_DETAIL
    )


@router.get("/local-auth/status")
def get_local_auth_status() -> LocalAuthStatusResponse:
    """Whether Local_Login is currently enabled on this device (D8)."""
    return LocalAuthStatusResponse(
        localLoginEnabled=local_login_config.is_local_login_enabled()
    )


@router.post("/local-auth/login")
def local_login(request: LocalLoginRequest) -> LocalLoginResponse:
    """Authenticate against the Local_Credential_Cache and issue a
    Local_Session_Token (Requirements 8.2, 8.3, 8.10, 9.5, 11.3)."""
    if not local_login_config.is_local_login_enabled():
        # Never issue a token while disabled (9.5).
        raise HTTPException(
            status_code=HTTP_403_FORBIDDEN, detail=LOCAL_LOGIN_DISABLED_DETAIL
        )

    tracker = lockout.get_default_tracker()

    # The lockout check, the credential verification and the count are one
    # step for the account name. The lockout check happens before any
    # credential verification (8.10). The verification is constant-shape
    # and logs the "no synchronized accounts available" diagnostic itself
    # when the cache is empty (11.3).
    outcome = tracker.attempt(
        request.username,
        lambda: credential_cache.verify_credentials(
            request.username, request.password
        ),
    )
    if outcome is lockout.LOCKED:
        # Locked accounts get the same uniform 401 as any other failure.
        logger.warning(
            "Local login rejected for account %s: account is locked out",
            request.username,
        )
        raise _uniform_login_failure()
    if outcome is None:
        logger.warning(
            "Local login failed for account %s: credentials did not match "
            "an enabled synchronized account",
            request.username,
        )
        raise _uniform_login_failure()

    account = outcome
    now = int(time.time())
    secret = session_tokens.get_or_create_secret()
    token = session_tokens.issue_token(secret, account.username, account.role, now)
    return LocalLoginResponse(
        token=token,
        expiresAt=now + session_tokens.TOKEN_LIFETIME_SECONDS,
        role=account.role,
        username=account.username,
    )


@authenticated_router.get("/local-auth/whoami")
def local_auth_whoami(request: Request) -> Dict[str, Any]:
    """Who this request was authorized as (mcp-servers design, Data Models
    "``AuthDecision`` and ``GET /local-auth/whoami``"). ``expiresAt`` is
    present for a credential (null when the introspection names none) and
    absent in the open-access row."""
    decision = getattr(request.state, "auth_decision", None) or ANONYMOUS_DECISION
    body: Dict[str, Any] = {
        "username": decision.username,
        "role": decision.role,
        "source": decision.source,
    }
    if decision.source != ANONYMOUS_DECISION.source:
        body["expiresAt"] = decision.expires_at
    return body


@authenticated_router.post("/local-auth/logout", status_code=204)
def local_logout(
    request: Request, token: Optional[str] = Depends(optional_oauth2_scheme)
) -> Response:
    """End the Local_Session_Token session whose token this request carries.

    ``authorize_request`` has validated the bearer credential and stored its
    decision. When that decision is a local session, the token's id is
    recorded until the token's expiry, so the token is refused from then on;
    other sessions of the account are not touched. A request that holds no
    local session changes nothing. The answer is 204 in every case.
    """
    decision = getattr(request.state, "auth_decision", None) or ANONYMOUS_DECISION
    if decision.source == "local_session":
        ended = session_tokens.token_id_and_expiry(token)
        if ended is not None:
            token_id, expires_at = ended
            session_revocations.get_default_revocations().revoke(token_id, expires_at)
            logger.info("Local session ended for account %s", decision.username)
    return Response(status_code=204)
