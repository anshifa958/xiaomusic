"""QQ Music and NetEase Cloud Music routes."""
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pathlib import Path

from xiaomusic.api.dependencies import verification, xiaomusic
from xiaomusic.platform_music import platform_music_service

router = APIRouter(dependencies=[Depends(verification)])


def _raise_api_error(exc):
    raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/platforms")
async def platform_page():
    page = Path(__file__).resolve().parents[2] / "static" / "platforms.html"
    return FileResponse(page)


@router.get("/api/platform/{provider}/status")
async def platform_status(provider: str):
    try:
        return await platform_music_service.login_status(provider)
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/{provider}/qr")
async def platform_qr(provider: str):
    try:
        return await platform_music_service.create_qr(provider)
    except Exception as exc:
        _raise_api_error(exc)


@router.get("/api/platform/{provider}/qr/check")
async def platform_qr_check(provider: str, key: str = Query(...)):
    try:
        return await platform_music_service.check_qr(provider, key)
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/{provider}/logout")
async def platform_logout(provider: str):
    try:
        return await platform_music_service.logout(provider)
    except Exception as exc:
        _raise_api_error(exc)


@router.get("/api/platform/{provider}/search")
async def platform_search(
    provider: str,
    keyword: str = Query(...),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=20),
):
    try:
        return await platform_music_service.search(provider, keyword, page, limit)
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/play")
async def platform_play(data: dict = Body(...)):
    provider = data.get("provider", "")
    song_id = data.get("song_id", "")
    did = data.get("did", "")
    if not did or not xiaomusic.did_exist(did):
        raise HTTPException(status_code=400, detail="请选择有效的小爱音箱")
    try:
        url = await platform_music_service.get_play_url(provider, str(song_id))
        return await xiaomusic.play_url(did=did, arg1=url)
    except Exception as exc:
        _raise_api_error(exc)
