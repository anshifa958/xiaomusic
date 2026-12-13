"""QQ Music and NetEase Cloud Music routes."""

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from xiaomusic.api.dependencies import config, verification, xiaomusic
from xiaomusic.lx_sources import lx_sources
from xiaomusic.platform_music import platform_music_service
from xiaomusic.voice_preference import (
    get_search_provider,
    get_voice_provider,
    set_search_provider,
    set_voice_provider,
)

router = APIRouter(dependencies=[Depends(verification)])


@router.get("/api/lx-sources")
async def get_lx_sources():
    return lx_sources.status()


@router.put("/api/lx-sources/settings")
async def update_lx_source_settings(data: dict):
    try:
        old_auto = lx_sources.settings()["auto_update"]
        settings = lx_sources.save_settings(data)
        if not old_auto and settings["auto_update"]:
            lx_sources.start_refresh()
        return settings
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/lx-sources/refresh")
async def refresh_lx_sources():
    return {"started": lx_sources.start_refresh()}


@router.post("/api/lx-sources/test")
async def test_lx_sources():
    return {"started": lx_sources.start_test_all()}


def _raise_api_error(exc):
    raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/platforms")
async def platform_page():
    page = Path(__file__).resolve().parents[2] / "static" / "platforms.html"
    return FileResponse(page, headers={"Cache-Control": "no-cache"})


@router.get("/api/voice-preference")
async def voice_preference():
    return {"provider": get_voice_provider(config.conf_path)}


@router.put("/api/voice-preference")
async def update_voice_preference(data: dict):
    try:
        set_voice_provider(config.conf_path, data.get("provider"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"provider": get_voice_provider(config.conf_path)}


@router.get("/api/search-preference")
async def search_preference():
    return {"provider": get_search_provider(config.conf_path)}


@router.put("/api/search-preference")
async def update_search_preference(data: dict):
    try:
        set_search_provider(config.conf_path, data.get("provider", ""))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"provider": get_search_provider(config.conf_path)}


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


@router.get("/api/platform/{provider}/playlists")
async def platform_playlists(provider: str):
    try:
        return await platform_music_service.list_playlists(provider)
    except Exception as exc:
        _raise_api_error(exc)


@router.get("/api/platform/{provider}/playlist/{playlist_id}")
async def platform_playlist_detail(provider: str, playlist_id: str):
    try:
        return await platform_music_service.playlist_detail(provider, playlist_id)
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/playlist/play")
async def platform_playlist_play(data: dict):
    provider = data.get("provider", "")
    playlist_id = str(data.get("playlist_id", ""))
    playlist_name = str(data.get("playlist_name", ""))
    did = data.get("did", "")
    if not did or not xiaomusic.did_exist(did):
        raise HTTPException(status_code=400, detail="请选择有效的小爱音箱")
    try:
        return await xiaomusic.platform_playlist_play(
            did, provider, playlist_id, playlist_name, str(data.get("song_id", ""))
        )
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/play")
async def platform_play(data: dict):
    provider = data.get("provider", "")
    song_id = data.get("song_id", "")
    did = data.get("did", "")
    if not did or not xiaomusic.did_exist(did):
        raise HTTPException(status_code=400, detail="请选择有效的小爱音箱")
    try:
        song = {
            "id": str(song_id),
            "title": str(data.get("title", "")),
            "artist": str(data.get("artist", "")),
            "duration": data.get("duration", 0),
        }
        return await xiaomusic.platform_play_songs(did, provider, [song])
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/api/platform/song/direct-link")
async def platform_direct_link(data: dict):
    """Resolve one song only when requested, using the normal playback fallback."""
    provider = data.get("provider", "")
    song_id = str(data.get("song_id") or "")
    if provider not in ("qq", "netease") or not song_id:
        raise HTTPException(status_code=400, detail="请选择有效的歌曲")
    song = {
        "id": song_id,
        "title": str(data.get("title") or ""),
        "artist": str(data.get("artist") or ""),
        "duration": data.get("duration") or 0,
    }
    if not song["title"] or not song["duration"] or provider == "qq":
        try:
            detail = await platform_music_service.song_detail(provider, song_id)
            song.update({key: value for key, value in detail.items() if value})
        except Exception:
            pass
    try:
        url = await platform_music_service.get_play_url(provider, song_id, song)
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("无效的音频链接")
        return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        raise HTTPException(status_code=502, detail="未找到可播放的直链") from exc


@router.post("/api/platform/control")
async def platform_control(data: dict):
    did = data.get("did", "")
    if not did or not xiaomusic.did_exist(did):
        raise HTTPException(status_code=400, detail="请选择有效的小爱音箱")
    try:
        return await xiaomusic.platform_control(
            did, data.get("action", ""), data.get("mode"), data.get("position")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _raise_api_error(exc)
