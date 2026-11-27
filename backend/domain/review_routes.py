from fastapi import APIRouter, Depends

from core.auth import actor, allow
from core.roles import REVIEW
from domain import review
from domain.forms import ReviewRequest

router = APIRouter(prefix='/reviews')


@router.get('')
def listing(user=Depends(actor)):
    return review.list_all()


@router.post('', status_code=201)
def start(form: ReviewRequest, user=Depends(actor)):
    allow(user, REVIEW)
    return review.start(form, user)


@router.get('/{code}')
def detail(code: str, user=Depends(actor)):
    return review.get(code)


@router.post('/{code}/resume')
def resume(code: str, user=Depends(actor)):
    allow(user, REVIEW)
    return review.resume(code, user)
