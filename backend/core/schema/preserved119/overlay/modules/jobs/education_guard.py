"""Keep generic job mutations outside the Education approval lifecycle."""
from fastapi import HTTPException
from core.registry import registry

EDUCATION_UNAVAILABLE = "Education policy unavailable"


def assert_generic_job_mutation_allowed(db, job_id: int) -> None:
    policy = registry.get_provider("EducationPolicyProvider")
    if policy is None:
        raise HTTPException(status_code=503, detail=EDUCATION_UNAVAILABLE)
    policy.assert_generic_job_mutation_allowed(db, job_id)


def assert_generic_model_reference_allowed(db, model_id: int | None) -> None:
    from core.interfaces.education_policy import assert_generic_model_reference_allowed as guard
    guard(db, model_id)
