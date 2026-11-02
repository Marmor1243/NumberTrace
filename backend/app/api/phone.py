from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.context import AppContext, get_ctx
from app.phone.numbers import SUPPORTED_REGIONS, PhoneError, normalize
from app.phone.store import PhoneConfig, public_view

router = APIRouter(prefix="/api/phone", tags=["phone"])


class PhoneUpdate(BaseModel):
    old_number: str | None = Field(None, max_length=40)
    new_number: str | None = Field(None, max_length=40)  # "" clears it
    region: str = Field("DE", min_length=2, max_length=2)


def _invalid(field: str) -> HTTPException:
    # Never echo the submitted value.
    return HTTPException(422, {"code": f"invalid_{field}", "message": "That doesn't look like a valid phone number for the selected country."})


@router.get("")
def get_phone(ctx: AppContext = Depends(get_ctx)):
    return {**public_view(ctx.phone.load()), "supported_regions": SUPPORTED_REGIONS}


@router.put("")
def put_phone(body: PhoneUpdate, ctx: AppContext = Depends(get_ctx)):
    current = ctx.phone.load()
    region = body.region.upper()
    try:
        old = normalize(body.old_number, region) if body.old_number else current.old_e164
        new = current.new_e164 if body.new_number is None else (normalize(body.new_number, region) if body.new_number else None)
    except PhoneError:
        raise _invalid("old_number" if body.old_number and not _valid(body.old_number, region) else "new_number") from None
    if old is None:
        raise HTTPException(422, {"code": "old_number_required", "message": "Enter your old phone number."})
    if old == new:
        raise HTTPException(422, {"code": "numbers_identical", "message": "The old and new number are the same."})
    changed = old != current.old_e164
    ctx.phone.save(PhoneConfig(old, new, region))
    if changed:
        ctx.repo.reset_evidence()  # levels depend on the old number, so stored evidence is no longer valid
    return {**public_view(ctx.phone.load()), "evidence_reset": changed and current.old_e164 is not None}


def _valid(raw: str, region: str) -> bool:
    try:
        normalize(raw, region)
        return True
    except PhoneError:
        return False


@router.delete("")
def delete_phone(ctx: AppContext = Depends(get_ctx)):
    existed = ctx.phone.delete()
    if existed:
        ctx.repo.reset_evidence()
    return {"deleted": existed}
