"""
Where `rbac_check` takes the use case of its permission check from
(functions/rbac_middleware.py).

A route whose use case is not the request's own parameter gives the
decorator a `usecase_resolver`: a callable that returns the use case of the
stored record the path names, or the one the JSON body names
(`usecase_from_body`). The permissions are then checked in exactly that use
case, and a `usecase_id` in the path, the query string or the body is not
read by the decorator.

Covers:
- the resolver's use case is the scope of the check and of `rbac_context`,
  whatever use case the request carries;
- no use case from the resolver: the 'global' scope with `allow_global`,
  400 without it;
- an error raised by the resolver is answered 500 and the handler is not
  called;
- `usecase_from_body` returns the body's value unchanged, or None;
- a route without a resolver resolves its use case as before (path, then
  query string, then body);
- the build routes check their permission at the 'global' scope, whatever
  the request carries: the three builders, and each of the nine route
  functions that carry one;
- every route of functions/ that `rbac_check` decorates, directly or
  through one of the middleware's `require_*` builders, either passes a
  `usecase_resolver` or is listed here as a route whose use case is the
  request's own parameter.

Every case runs with PORTAL_REGISTRY_ENFORCED off and on. Runs against the
moto-backed stack from conftest.py with the real shared_utils role
resolution.
"""
import ast
import importlib
import json
import pathlib
import sys
import uuid

import pytest

REGION = "us-east-1"
FUNCTIONS_DIR = pathlib.Path(__file__).resolve().parents[1] / "functions"


# --------------------------------------------------------------- fixtures

@pytest.fixture
def shared(aws_stack):
    import shared_utils
    return shared_utils


@pytest.fixture
def middleware(aws_stack):
    sys.modules.pop("rbac_middleware", None)
    import rbac_middleware
    return rbac_middleware


@pytest.fixture
def build_modules(middleware):
    """The build route modules, imported after `middleware` so that their
    decorators are built by the middleware module under test."""
    modules = {}
    for name in ("build_jobs", "build_fleet", "build_config"):
        sys.modules.pop(name, None)
        modules[name] = importlib.import_module(name)
    return modules


@pytest.fixture
def registry(shared):
    import boto3
    return boto3.resource("dynamodb", region_name=REGION).Table(
        shared.USER_ROLES_TABLE)


@pytest.fixture(params=["legacy", "enforced"])
def registry_mode(request, monkeypatch):
    if request.param == "enforced":
        monkeypatch.setenv("PORTAL_REGISTRY_ENFORCED", "true")
    else:
        monkeypatch.delenv("PORTAL_REGISTRY_ENFORCED", raising=False)
    return request.param


def make_user(role="Viewer"):
    user_id = f"user-{uuid.uuid4()}"
    return {"user_id": user_id, "email": f"{user_id}@example.com",
            "username": user_id, "role": role}


def provision(registry, user, role=None, usecase_id="global"):
    registry.put_item(Item={
        "user_id": user["user_id"], "usecase_id": usecase_id,
        "role": role or user["role"], "username": user["username"],
        "email": user["email"], "status": "enabled",
        "assigned_by": "test", "assigned_at": 1,
    })


def member_of(registry, usecase_id, role, account_role="Viewer"):
    """A user whose account-level role is `account_role` and who holds
    `role` in `usecase_id` only."""
    user = make_user(role=account_role)
    provision(registry, user)
    provision(registry, user, role=role, usecase_id=usecase_id)
    return user


def api_event(user, method="POST", resource="/things/{id}", path=None,
              query=None, body=None):
    return {
        "httpMethod": method, "resource": resource, "path": resource,
        "pathParameters": path, "queryStringParameters": query,
        "body": json.dumps(body) if body is not None else None,
        "requestContext": {"authorizer": {"claims": {
            "sub": user["user_id"], "email": user["email"],
            "cognito:username": user["username"],
            "custom:role": user["role"]}}},
    }


def scope_handler(event, context):
    return {"statusCode": 200, "body": json.dumps(
        {"scope": event["rbac_context"]["usecase_id"]})}


def new_usecase():
    return f"uc-{uuid.uuid4()}"


# ------------------------------------------------- resolver decides scope

class TestResolverDecidesTheScope:

    def test_permission_is_checked_in_the_resolved_use_case(
            self, shared, middleware, registry, registry_mode):
        own, other = new_usecase(), new_usecase()
        user = member_of(registry, own, "DataScientist")
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_JOBS], allow_global=True,
            usecase_resolver=lambda event: other)(scope_handler)

        for query, body in ((None, None), ({"usecase_id": own}, None),
                            (None, {"usecase_id": own}),
                            ({"usecase_id": own}, {"usecase_id": own})):
            response = handler(api_event(user, query=query, body=body), None)
            assert response["statusCode"] == 403, (query, body)
            assert json.loads(response["body"])["usecase_id"] == other

    def test_request_use_case_does_not_change_an_authorized_answer(
            self, shared, middleware, registry, registry_mode):
        own, other = new_usecase(), new_usecase()
        user = member_of(registry, own, "DataScientist")
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_JOBS], allow_global=True,
            usecase_resolver=lambda event: own)(scope_handler)

        for query, body in ((None, None), ({"usecase_id": other}, None),
                            (None, {"usecase_id": other}),
                            ({"usecase_id": "uc-unknown"}, None)):
            response = handler(api_event(user, query=query, body=body), None)
            assert response["statusCode"] == 200, (query, body)
            assert json.loads(response["body"]) == {"scope": own}

    def test_path_parameter_named_usecase_id_is_not_read(
            self, shared, middleware, registry, registry_mode):
        own, other = new_usecase(), new_usecase()
        user = member_of(registry, own, "DataScientist")
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_JOBS],
            usecase_resolver=lambda event: other)(scope_handler)
        response = handler(api_event(user, path={"usecase_id": own}), None)
        assert response["statusCode"] == 403


class TestNoUseCaseFromTheResolver:

    def test_global_scope_with_allow_global(
            self, shared, middleware, registry, registry_mode):
        own = new_usecase()
        member = member_of(registry, own, "DataScientist")
        account = make_user(role="DataScientist")
        provision(registry, account)
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_JOBS], allow_global=True,
            usecase_resolver=lambda event: None)(scope_handler)

        # The role held in one use case does not count at the 'global'
        # scope, also when the request names that use case.
        response = handler(api_event(member, query={"usecase_id": own}), None)
        assert response["statusCode"] == 403
        assert json.loads(response["body"])["usecase_id"] == "global"

        response = handler(api_event(account, query={"usecase_id": own}), None)
        assert response["statusCode"] == 200
        assert json.loads(response["body"]) == {"scope": "global"}

    def test_400_without_allow_global(
            self, shared, middleware, registry, registry_mode):
        own = new_usecase()
        user = member_of(registry, own, "UseCaseAdmin")
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_TEAMS],
            usecase_resolver=lambda event: None)(scope_handler)
        response = handler(api_event(user, query={"usecase_id": own}), None)
        assert response["statusCode"] == 400
        assert json.loads(response["body"]) == {
            "error": "Use case ID required", "parameter": "usecase_id"}

    def test_resolver_error_is_answered_500_without_calling_the_handler(
            self, shared, middleware, registry, registry_mode):
        user = make_user(role="PortalAdmin")
        provision(registry, user)
        calls = []

        def failing(event):
            raise RuntimeError("lookup failed")

        def handler(event, context):
            calls.append(event)
            return {"statusCode": 200, "body": "{}"}

        decorated = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_JOBS], allow_global=True,
            usecase_resolver=failing)(handler)
        response = decorated(api_event(user), None)
        assert response["statusCode"] == 500
        assert json.loads(response["body"]) == {
            "error": "Authorization check failed"}
        assert calls == []


# ------------------------------------------------------ usecase_from_body

class TestUsecaseFromBody:

    @pytest.mark.parametrize("body,expected", [
        ({"usecase_id": "uc-1"}, "uc-1"),
        ({"usecase_id": " uc-1 "}, " uc-1 "),
        ({"usecase_id": ""}, None),
        ({"usecase_id": None}, None),
        ({"usecase_id": 7}, None),
        ({"usecase_id": ["uc-1"]}, None),
        ({"usecase_id": {"id": "uc-1"}}, None),
        ({"other": "x"}, None),
        ({}, None),
    ])
    def test_value(self, middleware, body, expected):
        event = {"body": json.dumps(body)}
        assert middleware.usecase_from_body(event) == expected

    @pytest.mark.parametrize("raw", [None, "", "not json", "[1, 2]", '"text"'])
    def test_body_that_is_not_a_json_object(self, middleware, raw):
        assert middleware.usecase_from_body({"body": raw}) is None

    def test_path_and_query_are_not_read(self, middleware):
        event = {"pathParameters": {"usecase_id": "uc-path"},
                 "queryStringParameters": {"usecase_id": "uc-query"},
                 "body": json.dumps({"usecase_id": "uc-body"})}
        assert middleware.usecase_from_body(event) == "uc-body"
        event["body"] = json.dumps({})
        assert middleware.usecase_from_body(event) is None


# ----------------------------------------- routes without a resolver

class TestRoutesWithoutAResolver:

    def test_request_parameter_is_resolved_as_before(
            self, shared, middleware, registry, registry_mode):
        """Path, then query string, then body."""
        own = new_usecase()
        user = member_of(registry, own, "UseCaseAdmin")
        handler = middleware.rbac_check(
            [shared.Permission.MANAGE_LABELING_TEAMS])(scope_handler)

        for event in (
                api_event(user, path={"usecase_id": own},
                          query={"usecase_id": "uc-q"},
                          body={"usecase_id": "uc-b"}),
                api_event(user, query={"usecase_id": own},
                          body={"usecase_id": "uc-b"}),
                api_event(user, body={"usecase_id": own})):
            response = handler(event, None)
            assert response["statusCode"] == 200
            assert json.loads(response["body"]) == {"scope": own}

        response = handler(api_event(user), None)
        assert response["statusCode"] == 400


# ------------------------------------------------------------ build routes

# The nine build routes: (module, function, method, resource).
BUILD_ROUTES = [
    ("build_jobs", "submit_build", "POST", "/builds"),
    ("build_jobs", "list_builds", "GET", "/builds"),
    ("build_jobs", "get_build", "GET", "/builds/{id}"),
    ("build_jobs", "get_build_logs", "GET", "/builds/{id}/logs"),
    ("build_jobs", "list_build_branches", "GET", "/build-branches"),
    ("build_jobs", "cancel_build", "POST", "/builds/{id}/cancel"),
    ("build_jobs", "retry_build", "POST", "/builds/{id}/retry"),
    ("build_fleet", "list_build_servers", "GET", "/build-servers"),
    ("build_config", "get_build_config", "GET", "/build-config"),
]


class TestBuildRoutesCheckTheGlobalScope:

    BUILDERS = ("require_builds_read", "require_builds_submit",
                "require_builds_cancel")

    @pytest.mark.parametrize(
        "module,function,method,resource", BUILD_ROUTES,
        ids=[f"{module}.{function}" for module, function, _, _ in BUILD_ROUTES])
    def test_each_route_answers_a_role_held_in_one_use_case_with_403(
            self, build_modules, registry, registry_mode, module, function,
            method, resource):
        """Each route function, called as its router calls it: the check
        runs at the 'global' scope also when the request names the use case
        in which the caller holds the role, and the route's own code does
        not run."""
        own = new_usecase()
        user = member_of(registry, own, "DataScientist")
        route = getattr(build_modules[module], function)
        path = {"id": "bj-unknown"} if "{id}" in resource else None

        for query in (None, {"usecase_id": own}):
            response = route(
                api_event(user, method=method, resource=resource, path=path,
                          query=query), None)
            assert response["statusCode"] == 403, (function, query)
            assert json.loads(response["body"])["usecase_id"] == "global"

    @pytest.mark.parametrize("builder", BUILDERS)
    def test_role_held_in_one_use_case_does_not_count(
            self, middleware, registry, registry_mode, builder):
        own = new_usecase()
        user = member_of(registry, own, "DataScientist")
        handler = getattr(middleware, builder)()(scope_handler)

        for query, body in ((None, None), ({"usecase_id": own}, None),
                            (None, {"usecase_id": own})):
            response = handler(
                api_event(user, resource="/builds", query=query, body=body),
                None)
            assert response["statusCode"] == 403, (builder, query, body)
            assert json.loads(response["body"])["usecase_id"] == "global"

    @pytest.mark.parametrize("builder", BUILDERS)
    def test_account_level_build_operator_is_served(
            self, middleware, registry, registry_mode, builder):
        user = make_user(role="DataScientist")
        provision(registry, user)
        handler = getattr(middleware, builder)()(scope_handler)

        for query in (None, {"usecase_id": new_usecase()}):
            response = handler(
                api_event(user, resource="/builds", query=query), None)
            assert response["statusCode"] == 200, (builder, query)
            assert json.loads(response["body"]) == {"scope": "global"}


# ------------------------------------- every decorated route names its source

# Routes whose use case is the request's own parameter, so they pass no
# resolver. Anything else that `rbac_check` decorates has to say where its
# use case comes from.
REQUEST_NAMES_THE_USE_CASE = {
    # GET /labeling-teams?usecase_id=: lists the teams of the use case the
    # query names.
    ("dda_labeling", "list_labeling_teams"),
    # POST /labeling-preview/runs: its wrapper writes the body's use case
    # as the scope before the check.
    ("dda_labeling", "_start_preview_run"),
    # The labeler routes: an account-level permission; each handler serves
    # only tasks assigned to the caller in a team the caller is a member of.
    ("dda_labeling", "list_labeler_jobs"),
    ("dda_labeling", "get_next_labeler_task"),
    ("dda_labeling", "get_task_image_url"),
    ("dda_labeling", "submit_labeler_task"),
    ("dda_labeling", "report_presentation_failure"),
    ("dda_labeling", "steal_labeler_task"),
    ("dda_labeling", "get_labeler_job_pool"),
}


def middleware_builders():
    """{name: keyword names} of the functions of rbac_middleware.py that
    return `rbac_check(...)`: the decorators a route can carry in place of
    `@rbac_check(...)` itself."""
    tree = ast.parse(
        (FUNCTIONS_DIR / "rbac_middleware.py").read_text(encoding="utf-8"))
    builders = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for statement in node.body:
            value = getattr(statement, "value", None)
            if (isinstance(statement, ast.Return)
                    and isinstance(value, ast.Call)
                    and getattr(value.func, "id", None) == "rbac_check"):
                builders[node.name] = {
                    keyword.arg for keyword in value.keywords}
    return builders


def rbac_check_routes():
    """(module, function, keyword names of the `rbac_check` call) of every
    function under functions/ that carries an `@rbac_check(...)` decorator
    or one of the middleware's builders."""
    builders = middleware_builders()
    for path in sorted(FUNCTIONS_DIR.rglob("*.py")):
        module = path.relative_to(FUNCTIONS_DIR).with_suffix("").as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                called = isinstance(decorator, ast.Call)
                target = decorator.func if called else decorator
                name = getattr(target, "id", getattr(target, "attr", None))
                if name == "rbac_check" and called:
                    yield (module, node.name,
                           {keyword.arg for keyword in decorator.keywords})
                elif name in builders:
                    yield module, node.name, builders[name]


class TestEveryDecoratedRouteNamesItsUseCaseSource:

    def test_resolver_or_listed_as_request_scoped(self):
        routes = list(rbac_check_routes())
        assert routes, "no rbac_check route found"
        without = {(module, function) for module, function, keywords in routes
                   if "usecase_resolver" not in keywords}
        assert sorted(without - REQUEST_NAMES_THE_USE_CASE) == [], (
            "pass usecase_resolver=..., or list the route in "
            "REQUEST_NAMES_THE_USE_CASE with the reason")
        assert sorted(REQUEST_NAMES_THE_USE_CASE - without) == [], (
            "listed routes that pass a resolver or no longer exist")

    def test_routes_behind_a_builder_are_read_with_the_builders_call(self):
        """A route decorated with `@require_builds_read()` is read as
        decorated with the `rbac_check(...)` call that builder returns."""
        builders = middleware_builders()
        assert "usecase_resolver" in builders["require_builds_read"]
        assert "usecase_resolver" not in builders["require_workflow_read"]
        routes = {(module, function): keywords
                  for module, function, keywords in rbac_check_routes()}
        for route in (("build_jobs", "submit_build"),
                      ("build_jobs", "cancel_build"),
                      ("build_fleet", "list_build_servers"),
                      ("build_config", "get_build_config")):
            assert "usecase_resolver" in routes[route], route
