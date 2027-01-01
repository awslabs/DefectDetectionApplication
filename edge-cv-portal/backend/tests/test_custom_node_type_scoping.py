"""
Use case scoping of a Custom_Node_Type and the permission it needs
(functions/custom_node_types.py, POST /custom-node-types and
PUT /custom-node-types/{id}).

`usecase_ids` names the use cases whose palettes show the node type. The
route's permission on the owning use case covers the owning use case
itself. Each use case that a request adds to the scoping needs the same
permission in that use case: node-designer:register on registration,
node-designer:manage on an update. Use cases that are already in the stored
scoping, and use cases a request takes out of it, need nothing more.

Each case runs with PORTAL_REGISTRY_ENFORCED off and on, through the real
handler and role resolution on the moto-backed stack from conftest.py.
"""
import uuid

import pytest

from test_custom_node_types import NodeTypesEnv, make_declaration

REGISTER = "node-designer:register"
MANAGE = "node-designer:manage"


@pytest.fixture(params=["legacy", "enforced"])
def registry_mode(request, monkeypatch):
    if request.param == "enforced":
        monkeypatch.setenv("PORTAL_REGISTRY_ENFORCED", "true")
    else:
        monkeypatch.delenv("PORTAL_REGISTRY_ENFORCED", raising=False)
    return request.param


class ScopingEnv(NodeTypesEnv):
    """NodeTypesEnv with a second use case and users that hold an
    account-level role besides their role in a use case."""

    def __init__(self, stack, monkeypatch):
        super().__init__(stack, monkeypatch)
        self.grant(self.admin, "global", "Viewer")
        self.other = self.new_usecase()

    def new_usecase(self):
        usecase_id = f"uc-{uuid.uuid4()}"
        self.stack.tables.usecases.put_item(Item={
            "usecase_id": usecase_id, "name": usecase_id,
            "account_id": "123456789012"})
        return usecase_id

    def grant(self, user, usecase_id, role):
        self.stack.tables.user_roles.put_item(Item={
            "user_id": user["user_id"], "usecase_id": usecase_id,
            "role": role, "username": user["username"],
            "email": user["email"], "status": "enabled",
            "assigned_by": "test", "assigned_at": 1})

    def portal_admin(self):
        user = self.make_user(role="PortalAdmin")
        self.grant(user, "global", "PortalAdmin")
        return user

    def type_id(self):
        return f"custom_{uuid.uuid4().hex[:10]}"

    def stored_scoping(self, node_type_id):
        items = sorted(self.table_items(node_type_id),
                       key=lambda item: int(item["version"]))
        return list(items[-1]["usecase_ids"]) if items else None

    def denials(self, user):
        return [entry for entry in self.audit_entries("unauthorized_access")
                if entry["user_id"] == user["user_id"]]


@pytest.fixture
def senv(aws_stack, monkeypatch, registry_mode):
    return ScopingEnv(aws_stack, monkeypatch)


def assert_scoping_refused(status, body, usecase_id, permission):
    assert status == 403, body
    error = body["error"]
    assert error["code"] == "FORBIDDEN"
    assert usecase_id in error["message"]
    assert error["details"] == {
        "required_permissions": [permission],
        "usecase_id": usecase_id,
        "field": "usecase_ids",
    }


class TestRegistrationScoping:

    def test_added_use_case_needs_the_register_permission_there(self, senv):
        plugin = senv.seed_plugin()
        type_id = senv.type_id()

        status, body = senv.register(
            senv.admin, plugin, make_declaration(type_id),
            usecase_ids=[senv.usecase_id, senv.other])

        assert_scoping_refused(status, body, senv.other, REGISTER)
        assert senv.table_items(type_id) == []
        [denial] = senv.denials(senv.admin)
        assert denial["result"] == "denied"
        assert denial["details"]["usecase_id"] == senv.other
        assert denial["details"]["required_permissions"] == [REGISTER]

    def test_scoping_without_the_owning_use_case_is_checked_the_same(self, senv):
        plugin = senv.seed_plugin()
        type_id = senv.type_id()
        status, body = senv.register(
            senv.admin, plugin, make_declaration(type_id),
            usecase_ids=[senv.other])
        assert_scoping_refused(status, body, senv.other, REGISTER)
        assert senv.table_items(type_id) == []

    def test_use_case_in_which_the_caller_may_register_can_be_added(self, senv):
        senv.grant(senv.admin, senv.other, "UseCaseAdmin")
        plugin = senv.seed_plugin()
        type_id = senv.type_id()
        status, body = senv.register(
            senv.admin, plugin, make_declaration(type_id),
            usecase_ids=[senv.usecase_id, senv.other])
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == [senv.usecase_id, senv.other]

    @pytest.mark.parametrize("role", ["Viewer", "Operator", "DataScientist"])
    def test_other_roles_in_the_added_use_case_do_not_suffice(self, senv, role):
        senv.grant(senv.admin, senv.other, role)
        plugin = senv.seed_plugin()
        type_id = senv.type_id()
        status, body = senv.register(
            senv.admin, plugin, make_declaration(type_id),
            usecase_ids=[senv.usecase_id, senv.other])
        assert_scoping_refused(status, body, senv.other, REGISTER)

    def test_owning_use_case_alone_needs_nothing_more(self, senv):
        plugin = senv.seed_plugin()
        for usecase_ids in (None, [senv.usecase_id]):
            type_id = senv.type_id()
            extra = {} if usecase_ids is None else {"usecase_ids": usecase_ids}
            status, body = senv.register(
                senv.admin, plugin, make_declaration(type_id), **extra)
            assert status == 201, body
            assert body["nodeType"]["usecase_ids"] == [senv.usecase_id]

    def test_portal_admin_scopes_to_any_use_case(self, senv):
        plugin = senv.seed_plugin()
        type_id = senv.type_id()
        status, body = senv.register(
            senv.portal_admin(), plugin, make_declaration(type_id),
            usecase_ids=[senv.usecase_id, senv.other])
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == [senv.usecase_id, senv.other]


class TestUpdateScoping:

    def _registered(self, senv, usecase_ids):
        """A node type owned by the env's use case and scoped to
        `usecase_ids` by a PortalAdmin."""
        plugin = senv.seed_plugin()
        type_id = senv.type_id()
        status, body = senv.register(
            senv.portal_admin(), plugin, make_declaration(type_id),
            usecase_ids=usecase_ids)
        assert status == 201, body
        return type_id

    def test_added_use_case_needs_the_manage_permission_there(self, senv):
        type_id = self._registered(senv, [senv.usecase_id])
        status, body = senv.update(
            senv.admin, type_id, usecase_ids=[senv.usecase_id, senv.other])
        assert_scoping_refused(status, body, senv.other, MANAGE)
        assert senv.stored_scoping(type_id) == [senv.usecase_id]
        assert len(senv.table_items(type_id)) == 1

    def test_stored_scoping_can_be_sent_again(self, senv):
        """The registration wizard sends the stored scoping back with every
        update: use cases that are already in it need no permission of the
        caller."""
        stored = [senv.usecase_id, senv.other]
        type_id = self._registered(senv, stored)
        status, body = senv.update(
            senv.admin, type_id, usecase_ids=stored,
            declaration=make_declaration(type_id, displayName="Blur v2"))
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == stored
        assert body["nodeType"]["version"] == 2

    def test_update_without_usecase_ids_keeps_the_stored_scoping(self, senv):
        stored = [senv.usecase_id, senv.other]
        type_id = self._registered(senv, stored)
        status, body = senv.update(
            senv.admin, type_id,
            declaration=make_declaration(type_id, displayName="Blur v2"))
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == stored

    def test_scoping_can_be_narrowed(self, senv):
        type_id = self._registered(senv, [senv.usecase_id, senv.other])
        status, body = senv.update(
            senv.admin, type_id, usecase_ids=[senv.usecase_id])
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == [senv.usecase_id]

    def test_use_case_in_which_the_caller_may_manage_can_be_added(self, senv):
        senv.grant(senv.admin, senv.other, "UseCaseAdmin")
        type_id = self._registered(senv, [senv.usecase_id])
        status, body = senv.update(
            senv.admin, type_id, usecase_ids=[senv.usecase_id, senv.other])
        assert status == 201, body
        assert body["nodeType"]["usecase_ids"] == [senv.usecase_id, senv.other]

    def test_one_added_use_case_without_the_permission_refuses_the_update(
            self, senv):
        third = senv.new_usecase()
        senv.grant(senv.admin, senv.other, "UseCaseAdmin")
        type_id = self._registered(senv, [senv.usecase_id])
        status, body = senv.update(
            senv.admin, type_id,
            usecase_ids=[senv.usecase_id, senv.other, third])
        assert_scoping_refused(status, body, third, MANAGE)
        assert senv.stored_scoping(type_id) == [senv.usecase_id]
