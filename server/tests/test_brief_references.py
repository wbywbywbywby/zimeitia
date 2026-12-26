"""创作要求的资料校验与权限错误均需指向具体条目。"""

import pytest
from pydantic import ValidationError

from app.api.dependencies import Operator, check_verified_sources
from app.api.schemas.requests import ProjectCreate
from app.core.errors import DomainError
from app.mock import DEMO_BRIEF


def project_with_reference(**fields):
    first = {"title": "待核对的参考资料", "source_type": "other"}
    return ProjectCreate(brief={**DEMO_BRIEF, "references": [first, {**first, **fields}]})


@pytest.mark.parametrize(("field", "value"), [
    ("title", "  "), ("source_type", ""), ("published_at", "2025-02-29"),
    ("published_at", "2025/01/01"), ("url", "ftp://example.org"), ("url", "https://"),
])
def test_invalid_reference_points_to_field(field, value):
    with pytest.raises(ValidationError) as error:
        project_with_reference(**{field: value})
    assert error.value.errors()[0]["loc"] == ("brief", "references", 1, field)


def test_reference_verification_requires_explicit_action_and_role():
    sources = project_with_reference(published_at="2024-02-29", url="https://example.org/source").brief.references
    assert not any(source.verified for source in sources)
    operator = Operator("editor", "operator")
    check_verified_sources(operator, sources)
    sources[1].verified = True
    with pytest.raises(DomainError) as error:
        check_verified_sources(operator, sources)
    assert error.value.status_code == 403
    assert error.value.details["source_index"] == 1
    check_verified_sources(Operator("reviewer", "veterinary"), sources)
