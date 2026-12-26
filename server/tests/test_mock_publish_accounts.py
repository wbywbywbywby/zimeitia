"""离线验证模拟发布时选择同一渠道的多个账号。"""

from types import SimpleNamespace

import pytest

from app.core.errors import DomainError
from app.mock import MockProjects, MockPublishing


@pytest.fixture
def validate(monkeypatch):
    data = SimpleNamespace(
        projects={"project": {"brand_id": "brand"}},
        releases={"release": {"project_id": "project", "xhs_product_id": "x", "wechat_product_id": "w"}},
        publisher=SimpleNamespace(provider="test"),
    )
    projects = MockProjects(data)
    data.services = SimpleNamespace(projects=projects)
    publishing = MockPublishing(data)
    original_accounts = projects.list_accounts

    async def list_accounts(project_id):
        xhs, wechat = await original_accounts(project_id)
        return [
            xhs, wechat,
            dict(xhs, id="foreign", brand_id="other"),
            dict(xhs, id="inactive", authorized=False),
            dict(xhs, id="official", provider="official"),
            dict(xhs, id="second"),
        ]

    monkeypatch.setattr(projects, "list_accounts", list_accounts)

    async def check(account_ids, channels=("xhs",), confirm=True):
        payload = dict(release_id="release", previewed=True, previewed_product_ids=["x", "w"],
                       channels=list(channels), confirm=confirm, account_ids=account_ids)
        task = {"type": "release_preview", "target_id": "release"}
        await publishing.validator("auto", payload)(None, task)

    return check


@pytest.mark.parametrize("account_id", ["brand_xhs", "second"])
async def test_select_either_account_for_same_channel(validate, account_id):
    await validate({"xhs": account_id})
    await validate({"xhs": account_id, "wechat": "brand_wechat"}, channels=("xhs", "wechat"))


@pytest.mark.parametrize(("account_id", "code", "status"), [
    ("unknown", "invalid_target_account", 409),
    ("brand_wechat", "invalid_target_account", 409),
    ("foreign", "invalid_target_account", 409),
    ("inactive", "platform_authorization_missing", 422),
    ("official", "platform_authorization_missing", 422),
])
async def test_reject_invalid_account(validate, account_id, code, status):
    with pytest.raises(DomainError) as error:
        await validate({"xhs": account_id})
    assert (error.value.code, error.value.status_code) == (code, status)


@pytest.mark.parametrize(("channels", "account_ids", "confirm", "code"), [
    (("xhs", "wechat"), {"xhs": "second"}, True, "account_confirmation_required"),
    (("xhs",), {"xhs": "second", "wechat": "brand_wechat"}, True, "account_confirmation_required"),
    (("xhs", "xhs"), {"xhs": "second"}, True, "invalid_channels"),
    ((), {}, True, "invalid_channels"),
    (("xhs",), {"xhs": "second"}, False, "explicit_confirmation_required"),
])
async def test_require_exact_channel_selection_and_confirmation(validate, channels, account_ids, confirm, code):
    with pytest.raises(DomainError) as error:
        await validate(account_ids, channels, confirm)
    assert error.value.code == code
