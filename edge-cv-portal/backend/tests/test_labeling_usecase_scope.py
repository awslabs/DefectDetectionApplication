"""
The use case in which the labeling routes check their permission
(functions/dda_labeling.py, functions/labeling.py).

A route that acts on a stored record checks its permission in the use case
that record carries:

    DELETE /labeling-teams/{teamId}                    the team's
    POST   /labeling-teams/{teamId}/members            the team's
    DELETE /labeling-teams/{teamId}/members/{userId}   the team's
    DELETE /labeling/{id}                              the job's
    POST   /labeling/{id}/rerun-prelabels              the job's
    POST   /labeling/{id}/stop                         the job's
    GET    /labeling/{id}/review                       the job's
    POST   /labeling/{id}/review/decisions             the job's
    POST   /labeling/{id}/review/finalize              the job's
    GET    /labeling-preview/runs/{runId}              the run's

A route that creates a record checks its permission in the use case its
body names, which is the use case it writes to:

    POST /labeling-teams
    POST /labeling            (Ground Truth backend)

A `usecase_id` anywhere else in the request does not take part. Each case
runs with PORTAL_REGISTRY_ENFORCED off and on, through the real module
handlers, `rbac_check` and role resolution, on the moto-backed stack from
conftest.py. The caller of every case holds an account-level Viewer role
and one role in exactly one use case, so the answer shows which use case
the route checked.
"""
import json
import sys
import uuid

import pytest
from botocore.exceptions import ClientError


# ----------------------------------------------------- fake Cognito client

class FakeCognitoClient:
    """`list_users` with a `sub = "..."` filter and `admin_get_user`, the
    two calls dda_labeling makes to resolve a team member."""

    def __init__(self):
        self.users = {}

    def add_labeler(self):
        sub = str(uuid.uuid4())
        self.users[sub] = {"sub": sub, "email": f"{sub}@example.com",
                           "custom:role": "DataLabeler"}
        return sub

    def list_users(self, UserPoolId=None, Filter=None, Limit=None):
        sub = (Filter or "").split('"')[1] if '"' in (Filter or "") else ""
        attrs = self.users.get(sub)
        if not attrs:
            return {"Users": []}
        return {"Users": [{"Username": sub, "Attributes": [
            {"Name": name, "Value": value} for name, value in attrs.items()]}]}

    def admin_get_user(self, UserPoolId=None, Username=None):
        raise ClientError({"Error": {"Code": "UserNotFoundException",
                                     "Message": "User does not exist."}},
                          "AdminGetUser")


# --------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def dda(aws_stack):
    sys.modules.pop("dda_labeling", None)
    import dda_labeling
    dda_labeling.cognito_client = FakeCognitoClient()
    dda_labeling.USER_POOL_ID = "us-east-1_scope-test-pool"
    return dda_labeling


@pytest.fixture(scope="module")
def labeling(aws_stack):
    sys.modules.pop("labeling", None)
    import labeling
    return labeling


@pytest.fixture(params=["legacy", "enforced"])
def registry_mode(request, monkeypatch):
    if request.param == "enforced":
        monkeypatch.setenv("PORTAL_REGISTRY_ENFORCED", "true")
    else:
        monkeypatch.delenv("PORTAL_REGISTRY_ENFORCED", raising=False)
    return request.param


class ScopeEnv:
    """Two use cases and the records of one request, fresh per test."""

    def __init__(self, stack, dda, labeling):
        self.tables = stack.tables
        self.dda = dda
        self.labeling = labeling
        self.own = f"uc-{uuid.uuid4()}"
        self.other = f"uc-{uuid.uuid4()}"
        for usecase_id in (self.own, self.other):
            self.tables.usecases.put_item(Item={
                "usecase_id": usecase_id, "name": usecase_id,
                "account_id": "123456789012"})

    # ------------------------------------------------------------ users
    def user(self, account_role="Viewer", **roles):
        """A user with an account-level role and a role in each use case
        named by `roles` ({usecase_id: role})."""
        user_id = f"user-{uuid.uuid4()}"
        user = {"user_id": user_id, "email": f"{user_id}@example.com",
                "username": user_id, "role": account_role}
        self._grant(user, "global", account_role)
        for usecase_id, role in roles.items():
            self._grant(user, usecase_id, role)
        return user

    def member(self, usecase_id, role):
        return self.user(**{usecase_id: role})

    def _grant(self, user, usecase_id, role):
        self.tables.user_roles.put_item(Item={
            "user_id": user["user_id"], "usecase_id": usecase_id,
            "role": role, "username": user["username"],
            "email": user["email"], "status": "enabled",
            "assigned_by": "test", "assigned_at": 1})

    # ---------------------------------------------------------- records
    def put_team(self, usecase_id):
        team_id = f"team-{uuid.uuid4()}"
        self.tables.labeling_teams.put_item(Item={
            "team_id": team_id, "sk": "META", "usecase_id": usecase_id,
            "team_name": f"team {team_id}", "created_at": 1,
            "created_by": "seed"})
        return team_id

    def put_member(self, team_id, user_id):
        self.tables.labeling_teams.put_item(Item={
            "team_id": team_id, "sk": f"MEMBER#{user_id}",
            "user_id": user_id, "email": f"{user_id}@example.com",
            "added_at": 1, "added_by": "seed"})

    def team_items(self, team_id):
        from boto3.dynamodb.conditions import Key
        return self.tables.labeling_teams.query(
            KeyConditionExpression=Key("team_id").eq(team_id))["Items"]

    def put_job(self, usecase_id, **attrs):
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        item = {"job_id": job_id, "usecase_id": usecase_id,
                "job_name": f"job {job_id}", "created_at": 1,
                "status": "InProgress", "labeling_backend": "DDA",
                "task_type": "Classification",
                "label_set": ["normal", "anomaly"], "image_count": 1}
        item.update(attrs)
        self.tables.labeling_jobs.put_item(Item=item)
        return job_id

    def put_failed_task(self, job_id):
        self.tables.labeling_tasks.put_item(Item={
            "job_id": job_id, "task_id": "task-000000", "status": "Assigned",
            "assignee_user_id": "someone", "prelabel_status": "Failed"})

    def put_result_task(self, job_id, decision=None):
        """A task whose auto-label result is available, with an optional
        review decision."""
        item = {"job_id": job_id, "task_id": "task-000000",
                "status": "Assigned", "assignee_user_id": "AUTO",
                "prelabel_status": "Available"}
        if decision:
            item["review_decision"] = decision
        self.tables.labeling_tasks.put_item(Item=item)

    def job(self, job_id):
        return self.tables.labeling_jobs.get_item(
            Key={"job_id": job_id}).get("Item")

    def tasks(self, job_id):
        from boto3.dynamodb.conditions import Key
        return self.tables.labeling_tasks.query(
            KeyConditionExpression=Key("job_id").eq(job_id))["Items"]

    def put_preview_run(self, usecase_id, created_by):
        run_id = f"prv-{uuid.uuid4().hex[:12]}"
        self.tables.labeling_tasks.put_item(Item={
            "job_id": self.dda._preview_run_pk(run_id), "task_id": "RUN",
            "usecase_id": usecase_id, "created_by": created_by,
            "status": "Succeeded", "sample_count": 0})
        return run_id

    def audit_denials(self, user):
        return [item for item in self.tables.audit_log.scan()["Items"]
                if item.get("user_id") == user["user_id"]
                and item.get("action") == "unauthorized_access"]

    # ----------------------------------------------------------- invoke
    def call(self, module, method, resource, user, path=None, query=None,
             body=None):
        concrete = resource
        for name, value in (path or {}).items():
            concrete = concrete.replace("{" + name + "}", value)
        event = {
            "httpMethod": method, "resource": resource,
            "path": f"/v1{concrete}", "pathParameters": path or None,
            "queryStringParameters": query,
            "body": json.dumps(body) if body is not None else None,
            "requestContext": {"authorizer": {"claims": {
                "sub": user["user_id"], "email": user["email"],
                "cognito:username": user["username"],
                "custom:role": user["role"]}}},
        }
        response = module.handler(event, None)
        return response["statusCode"], json.loads(response["body"])


@pytest.fixture
def env(aws_stack, dda, labeling, registry_mode):
    return ScopeEnv(aws_stack, dda, labeling)


# ------------------------------------------------ routes on a stored record
#
# One entry per route: the role that holds the route's permission, how to
# seed a record in a use case, how to call the route on it, the status of
# an authorized call, and a reading of the record that must not change
# when the call is refused.

class Route:
    name = ""
    role = "DataScientist"
    ok = 200
    # `rbac_check` names the use case it checked in the body of its 403.
    refusal_names_use_case = True

    def module(self, env):
        return env.dda

    def seed(self, env, usecase_id, caller):
        raise NotImplementedError

    def request(self, record):
        raise NotImplementedError

    def state(self, env, record):
        raise NotImplementedError


class TeamDelete(Route):
    name = "DELETE /labeling-teams/{teamId}"
    role = "UseCaseAdmin"

    def seed(self, env, usecase_id, caller):
        return {"team_id": env.put_team(usecase_id)}

    def request(self, record):
        return ("DELETE", "/labeling-teams/{teamId}",
                {"teamId": record["team_id"]}, None)

    def state(self, env, record):
        return sorted(item["sk"] for item in env.team_items(record["team_id"]))


class TeamMemberAdd(TeamDelete):
    name = "POST /labeling-teams/{teamId}/members"
    ok = 201

    def seed(self, env, usecase_id, caller):
        return {"team_id": env.put_team(usecase_id),
                "labeler": env.dda.cognito_client.add_labeler()}

    def request(self, record):
        return ("POST", "/labeling-teams/{teamId}/members",
                {"teamId": record["team_id"]}, {"user_id": record["labeler"]})


class TeamMemberRemove(TeamDelete):
    name = "DELETE /labeling-teams/{teamId}/members/{userId}"

    def seed(self, env, usecase_id, caller):
        team_id = env.put_team(usecase_id)
        labeler = env.dda.cognito_client.add_labeler()
        env.put_member(team_id, labeler)
        return {"team_id": team_id, "labeler": labeler}

    def request(self, record):
        return ("DELETE", "/labeling-teams/{teamId}/members/{userId}",
                {"teamId": record["team_id"], "userId": record["labeler"]},
                None)


class JobDelete(Route):
    name = "DELETE /labeling/{id}"
    ok = 202

    def seed(self, env, usecase_id, caller):
        return {"job_id": env.put_job(usecase_id, status="Stopped")}

    def request(self, record):
        return "DELETE", "/labeling/{id}", {"id": record["job_id"]}, None

    def state(self, env, record):
        return env.job(record["job_id"])


class JobRerun(JobDelete):
    name = "POST /labeling/{id}/rerun-prelabels"

    def seed(self, env, usecase_id, caller):
        job_id = env.put_job(
            usecase_id, auto_label={"enabled": True, "model": "bedrock"})
        env.put_failed_task(job_id)
        return {"job_id": job_id}

    def request(self, record):
        return ("POST", "/labeling/{id}/rerun-prelabels",
                {"id": record["job_id"]}, None)


class JobStop(JobDelete):
    name = "POST /labeling/{id}/stop"
    ok = 200

    def module(self, env):
        return env.labeling

    def seed(self, env, usecase_id, caller):
        return {"job_id": env.put_job(usecase_id)}

    def request(self, record):
        return "POST", "/labeling/{id}/stop", {"id": record["job_id"]}, None


class ReviewGet(JobDelete):
    name = "GET /labeling/{id}/review"
    role = "UseCaseAdmin"
    ok = 200

    def seed(self, env, usecase_id, caller):
        return {"job_id": env.put_job(usecase_id, skip_verification=True)}

    def request(self, record):
        return "GET", "/labeling/{id}/review", {"id": record["job_id"]}, None


class ReviewDecisions(ReviewGet):
    name = "POST /labeling/{id}/review/decisions"

    def seed(self, env, usecase_id, caller):
        job_id = env.put_job(usecase_id, skip_verification=True)
        env.put_result_task(job_id)
        return {"job_id": job_id}

    def request(self, record):
        return ("POST", "/labeling/{id}/review/decisions",
                {"id": record["job_id"]},
                {"decisions": {"task-000000": "rejected"}})

    def state(self, env, record):
        return env.job(record["job_id"]), env.tasks(record["job_id"])


class ReviewFinalize(ReviewDecisions):
    name = "POST /labeling/{id}/review/finalize"

    def seed(self, env, usecase_id, caller):
        job_id = env.put_job(usecase_id, skip_verification=True)
        env.put_result_task(job_id, decision="accepted")
        return {"job_id": job_id}

    def request(self, record):
        return ("POST", "/labeling/{id}/review/finalize",
                {"id": record["job_id"]}, None)


class PreviewRunGet(Route):
    name = "GET /labeling-preview/runs/{runId}"
    # The route answers one fixed 403 body.
    refusal_names_use_case = False

    def seed(self, env, usecase_id, caller):
        return {"run_id": env.put_preview_run(usecase_id, caller["user_id"])}

    def request(self, record):
        return ("GET", "/labeling-preview/runs/{runId}",
                {"runId": record["run_id"]}, None)

    def state(self, env, record):
        return None


RECORD_ROUTES = [TeamDelete(), TeamMemberAdd(), TeamMemberRemove(),
                 JobDelete(), JobRerun(), JobStop(), ReviewGet(),
                 ReviewDecisions(), ReviewFinalize(), PreviewRunGet()]


def _call(env, route, user, record, query=None, body_usecase=None):
    method, resource, path, body = route.request(record)
    if body_usecase is not None:
        body = dict(body or {}, usecase_id=body_usecase)
    return env.call(route.module(env), method, resource, user, path=path,
                    query=query, body=body)


@pytest.mark.parametrize("route", RECORD_ROUTES, ids=lambda r: r.name)
class TestRecordRoutes:

    def test_permission_is_checked_in_the_records_use_case(self, env, route):
        """The caller holds the route's role in one use case and the record
        is in another: 403, the record unchanged, whatever use case the
        request names and wherever it names it."""
        caller = env.member(env.own, route.role)
        record = route.seed(env, env.other, caller)
        before = route.state(env, record)

        for query, body_usecase in ((None, None), ({"usecase_id": env.own}, None),
                                    (None, env.own),
                                    ({"usecase_id": env.own}, env.own)):
            status, body = _call(env, route, caller, record, query=query,
                                 body_usecase=body_usecase)
            assert status == 403, (route.name, query, body_usecase, body)
            if route.refusal_names_use_case:
                assert body.get("usecase_id") == env.other, (
                    route.name, query, body_usecase, body)
            assert route.state(env, record) == before

        denials = env.audit_denials(caller)
        assert denials, "the refusals are recorded"
        assert {d["details"]["usecase_id"] for d in denials} == {env.other}

    def test_request_use_case_does_not_change_an_authorized_answer(
            self, env, route):
        """The caller holds the route's role in the record's use case: the
        route answers as it does for a request that names no use case,
        also when the request names another use case or an unknown one."""
        caller = env.member(env.own, route.role)
        for query in (None, {"usecase_id": env.own}, {"usecase_id": env.other},
                      {"usecase_id": f"uc-{uuid.uuid4()}"}):
            record = route.seed(env, env.own, caller)
            status, body = _call(env, route, caller, record, query=query)
            assert status == route.ok, (route.name, query, body)

    def test_unknown_record_is_checked_at_the_account_level(self, env, route):
        """No record: the permission is checked at the 'global' scope, in
        which a role held in one use case does not count. A caller whose
        account-level role holds the permission is answered that the
        record does not exist."""
        caller = env.member(env.own, route.role)
        record = route.seed(env, env.own, caller)
        method, resource, path, body = route.request(record)
        missing = {name: (value if name == "userId" else f"missing-{uuid.uuid4()}")
                   for name, value in path.items()}

        for query in (None, {"usecase_id": env.own}):
            status, answer = env.call(route.module(env), method, resource,
                                      caller, path=missing, query=query,
                                      body=body)
            assert status == 403, (route.name, query, answer)

        account_holder = env.user(account_role=route.role)
        status, answer = env.call(route.module(env), method, resource,
                                  account_holder, path=missing,
                                  query={"usecase_id": env.own}, body=body)
        assert status == 404, (route.name, answer)


# ------------------------------------------------ routes that create a record

class TestTeamCreation:
    """POST /labeling-teams."""

    def _teams(self, env, usecase_id):
        from boto3.dynamodb.conditions import Key
        return env.tables.labeling_teams.query(
            IndexName="usecase-teams-index",
            KeyConditionExpression=Key("usecase_id").eq(usecase_id))["Items"]

    def test_permission_is_checked_in_the_use_case_of_the_body(self, env):
        caller = env.member(env.own, "UseCaseAdmin")
        for query in (None, {"usecase_id": env.own}):
            status, body = env.call(
                env.dda, "POST", "/labeling-teams", caller, query=query,
                body={"usecase_id": env.other, "team_name": "line 1"})
            assert status == 403, (query, body)
            assert body["usecase_id"] == env.other
        assert self._teams(env, env.other) == []

    def test_query_string_does_not_change_an_authorized_answer(self, env):
        caller = env.member(env.own, "UseCaseAdmin")
        for index, query in enumerate((None, {"usecase_id": env.own},
                                       {"usecase_id": env.other})):
            status, body = env.call(
                env.dda, "POST", "/labeling-teams", caller, query=query,
                body={"usecase_id": env.own, "team_name": f"line {index}"})
            assert status == 201, (query, body)
            assert body["team"]["usecase_id"] == env.own
        assert len(self._teams(env, env.own)) == 3

    def test_body_without_use_case_is_a_400(self, env):
        caller = env.member(env.own, "UseCaseAdmin")
        status, body = env.call(
            env.dda, "POST", "/labeling-teams", caller,
            query={"usecase_id": env.own}, body={"team_name": "line 1"})
        assert status == 400, body
        assert self._teams(env, env.own) == []

    @pytest.mark.parametrize("value", ["", 7, ["list"], {"id": "map"}],
                             ids=["empty", "number", "list", "object"])
    def test_body_use_case_that_is_not_a_name_is_a_400(self, env, value):
        """A body `usecase_id` that is not a non-empty string names no use
        case: 400, and no team is created in the use case the query string
        names."""
        caller = env.member(env.own, "UseCaseAdmin")
        if value == ["list"]:
            value = [env.own]
        status, body = env.call(
            env.dda, "POST", "/labeling-teams", caller,
            query={"usecase_id": env.own},
            body={"usecase_id": value,
                  "team_name": f"line {uuid.uuid4().hex[:8]}"})
        assert status == 400, body
        assert self._teams(env, env.own) == []


class TestGroundTruthJobCreation:
    """POST /labeling with labeling_backend GroundTruth. The body leaves
    `workforce_arn` out, so a request that passes the permission check is
    answered 400 by the handler's own validation, before any AWS call."""

    BODY = {"labeling_backend": "GroundTruth", "job_name": "gt job",
            "dataset_prefix": "images/", "task_type": "Classification",
            "label_categories": ["ok", "defect"]}

    def test_permission_is_checked_in_the_use_case_of_the_body(self, env):
        caller = env.member(env.own, "DataScientist")
        for query in (None, {"usecase_id": env.own}):
            status, body = env.call(
                env.labeling, "POST", "/labeling", caller, query=query,
                body=dict(self.BODY, usecase_id=env.other))
            assert status == 403, (query, body)
            assert body["usecase_id"] == env.other

    def test_query_string_does_not_change_an_authorized_answer(self, env):
        caller = env.member(env.own, "DataScientist")
        for query in (None, {"usecase_id": env.own}, {"usecase_id": env.other}):
            status, body = env.call(
                env.labeling, "POST", "/labeling", caller, query=query,
                body=dict(self.BODY, usecase_id=env.own))
            assert status == 400, (query, body)
            assert body == {"error": "workforce_arn is required"}

    @pytest.mark.parametrize("kind", ["number", "list", "object"])
    def test_body_use_case_that_is_not_a_name_is_checked_at_the_account_level(
            self, env, kind):
        """A body `usecase_id` that is not a string names no use case: the
        permission is checked at the 'global' scope, in which a role held
        in one use case does not count, also when the query string names
        that use case."""
        value = {"number": 7, "list": [env.own], "object": {"id": env.own}}[kind]
        caller = env.member(env.own, "DataScientist")
        for query in (None, {"usecase_id": env.own}):
            status, body = env.call(
                env.labeling, "POST", "/labeling", caller, query=query,
                body=dict(self.BODY, usecase_id=value))
            assert status == 403, (kind, query, body)
            assert body["usecase_id"] == "global"

    def test_body_use_case_that_is_not_a_name_reaches_no_use_case_account(
            self, env, monkeypatch):
        """A caller whose account-level role holds the permission passes
        the check at the 'global' scope. The handler then finds no use case
        under such a value and answers an error before it assumes any use
        case's role."""
        assumed = []

        def assume(*args, **kwargs):
            assumed.append(args)
            raise RuntimeError("no role is assumed in this test")

        monkeypatch.setattr(env.labeling, "assume_usecase_role", assume)
        caller = env.user(account_role="DataScientist")
        workteam = "arn:aws:sagemaker:us-east-1:123456789012:workteam/private-crowd/line"
        for value in (7, [env.own], {"id": env.own}):
            status, body = env.call(
                env.labeling, "POST", "/labeling", caller,
                query={"usecase_id": env.own},
                body=dict(self.BODY, usecase_id=value, workforce_arn=workteam))
            assert status >= 400, (value, body)
        assert assumed == []
