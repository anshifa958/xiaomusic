import asyncio
import base64
import os
import shutil
import uuid
from urllib.parse import urlparse

import aiohttp
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from fastapi.responses import (
    FileResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.background import BackgroundTask

from xiaomusic.api.dependencies import (
    access_key_verification,
    config,
    log,
    verification,
    xiaomusic,
)
from xiaomusic.audio_playback import fill_missing_duration, inspect_audio
from xiaomusic.music_library import get_proxy_token
from xiaomusic.platform_music import platform_music_service
from xiaomusic.utils.file_utils import (
    clean_temp_dir,
)
from xiaomusic.utils.system_utils import try_add_access_control_param

router = APIRouter()


@router.get("/online-stream/{token}/{index}")
async def online_stream(token: str, index: int):
    """Resolve the current song on demand, avoiding expired playlist URLs."""
    import secrets

    queue = next(
        (
            q
            for q in xiaomusic._platform_queues.values()
            if q.get("native")
            and secrets.compare_digest(q.get("stream_token", ""), token)
        ),
        None,
    )
    if not queue or index < 0 or index >= len(queue["songs"]):
        raise HTTPException(status_code=404, detail="播放链接已失效")
    try:
        url = await platform_music_service.get_play_url(
            queue["provider"], queue["songs"][index]["id"], queue["songs"][index]
        )
        transcode, duration = await inspect_audio(url)
        song = queue["songs"][index]
        fill_missing_duration(song, queue["provider"], duration)
        if queue.get("current") is song and not queue.get("duration") and duration:
            queue["duration"] = duration
        if transcode:
            response = await _transcode_mp3(url)
            queue.setdefault("source_urls", {})[index] = url
            return response
        proxy_url = xiaomusic.music_library._get_proxy_url(url, is_radio=False)
        queue.setdefault("source_urls", {})[index] = url
        return RedirectResponse(
            proxy_url, status_code=302, headers={"Cache-Control": "no-store"}
        )
    except Exception as exc:
        log.warning("在线歌曲链接获取失败：%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="无法获取在线歌曲链接") from exc


def _process_m3u8_content(m3u8_content: str, base_url: str, is_radio: bool) -> str:
    """处理 m3u8 文件内容，将资源 URL 替换为代理 URL

    Args:
        m3u8_content: m3u8 文件内容
        base_url: m3u8 文件的 URL（用于解析相对路径）
        is_radio: 是否为电台直播流

    Returns:
        str: 处理后的 m3u8 内容
    """
    from urllib.parse import urljoin

    lines = m3u8_content.split("\n")
    processed_lines = []

    for line in lines:
        stripped_line = line.strip()

        # 跳过注释行和空行
        if not stripped_line or stripped_line.startswith("#"):
            processed_lines.append(line)
            continue

        # 处理资源行（.ts、.m3u8 等）
        # 判断是否为 URL（包含协议或以 / 开头）
        if stripped_line.startswith(("http://", "https://", "/")):
            # 绝对 URL，直接使用
            resource_url = stripped_line
        else:
            # 相对 URL，需要拼接
            resource_url = urljoin(base_url, stripped_line)

        # 将资源 URL 替换为代理 URL，使用路径参数方式
        urlb64 = base64.b64encode(resource_url.encode("utf-8")).decode("utf-8")
        proxy_type = "radio" if is_radio else "music"
        proxy_url = f"/proxy/{proxy_type}?urlb64={urlb64}"

        processed_lines.append(proxy_url)

    return "\n".join(processed_lines)


@router.post("/api/file/cleantempdir")
async def cleantempdir(Verifcation=Depends(verification)):
    await clean_temp_dir(xiaomusic.config)
    log.info("clean_temp_dir ok")
    return {"ret": "OK"}


def safe_redirect(url):
    """安全重定向"""
    url = try_add_access_control_param(config, url)
    url = url.replace("\\", "")
    if not urlparse(url).netloc and not urlparse(url).scheme:
        log.debug(f"redirect to {url}")
        return RedirectResponse(url=url)
    return None


@router.get("/music/{file_path:path}")
async def music_file(request: Request, file_path: str, key: str = "", code: str = ""):
    """音乐文件访问"""
    if not access_key_verification(f"/music/{file_path}", key, code):
        raise HTTPException(status_code=404, detail="File not found")

    # TTS files are temporary output, not a local music library.
    temp_base = os.path.realpath(config.temp_path)
    if file_path.startswith("temp/"):
        temp_name = file_path[5:]
        absolute_file_path = os.path.realpath(os.path.join(temp_base, temp_name))
    else:
        absolute_file_path = os.path.realpath(
            os.path.join(config.music_path, file_path)
        )
    if os.path.commonpath(
        [temp_base, absolute_file_path]
    ) != temp_base or not os.path.isfile(absolute_file_path):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(absolute_file_path)


@router.options("/music/{file_path:path}")
async def music_options():
    """音乐文件 OPTIONS"""
    headers = {
        "Accept-Ranges": "bytes",
    }
    return Response(headers=headers)


@router.get("/picture/{file_path:path}")
async def get_picture(request: Request, file_path: str, key: str = "", code: str = ""):
    """图片文件访问"""
    if not access_key_verification(f"/picture/{file_path}", key, code):
        raise HTTPException(status_code=404, detail="File not found")

    absolute_path = os.path.abspath(config.picture_cache_path)
    absolute_file_path = os.path.normpath(os.path.join(absolute_path, file_path))
    if not absolute_file_path.startswith(absolute_path + os.sep):
        raise HTTPException(status_code=404, detail="File not found")
    if not os.path.exists(absolute_file_path):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(absolute_file_path)


# bilibili CDN 精确域名后缀列表，避免 mcdn 等子串误伤其他插件
_BILI_CDN_SUFFIXES = ("bilivideo.com", "bilivideo.cn", "hdslb.com")


def _is_bili_cdn(netloc: str) -> bool:
    """精确匹配 bilibili CDN 域名（含子域名），不做宽泛子串匹配。

    注意 netloc 可能带端口（如 xy123.mcdn.bilivideo.cn:8082），匹配前需去掉端口。
    """
    host = (netloc or "").split(":", 1)[0].lower()
    return any(host == s or host.endswith("." + s) for s in _BILI_CDN_SUFFIXES)


async def _proxy_handler(urlb64: str, is_radio: bool, request: Request):
    """代理处理核心逻辑

    Args:
        urlb64: Base64编码的URL
        is_radio: 是否为电台直播流

    Returns:
        Response: 代理响应
    """
    request_id = uuid.uuid4().hex[:8]
    try:
        # 将Base64编码的URL解码为字符串
        url_bytes = base64.b64decode(urlb64)
        url = url_bytes.decode("utf-8")
    except Exception as e:
        log.exception(
            f"[proxy:{request_id}] Base64解码失败 is_radio={is_radio} urlb64_prefix={urlb64[:80]!r}"
        )
        raise HTTPException(status_code=400, detail=f"Base64解码失败: {str(e)}") from e

    log.info(f"[proxy:{request_id}] start is_radio={is_radio} url={url[:500]}")

    parsed_url, url = xiaomusic.music_library.expand_self_url(url)
    log.info(
        f"[proxy:{request_id}] expand_self_url parsed={parsed_url} final_url={url[:500]}"
    )
    if not parsed_url.scheme or not parsed_url.netloc:
        invalid_url_exc = ValueError("URL缺少协议或域名")
        log.warning(
            f"[proxy:{request_id}] invalid url parsed={parsed_url} final_url={url[:500]}"
        )
        raise HTTPException(
            status_code=400, detail="无效的URL格式"
        ) from invalid_url_exc

    # 直播流使用更长的超时时间（24小时），普通文件使用10分钟
    timeout_seconds = 86400 if is_radio else 600
    log.info(
        f"[proxy:{request_id}] mode={'radio' if is_radio else 'music'} timeout={timeout_seconds}s netloc={parsed_url.netloc}"
    )

    session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=timeout_seconds, sock_read=300),
        connector=aiohttp.TCPConnector(ssl=True),
    )

    # 复用经过验证的请求头配置
    def gen_headers(parsed_url):
        headers = {
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
            "cache-control": "no-cache",
            "pragma": "no-cache",
            "priority": "u=0, i",
            "sec-ch-ua": '"Google Chrome";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
            "sec-fetch-dest": "document",
            "sec-fetch-mode": "navigate",
            "sec-fetch-site": "none",
            "sec-fetch-user": "?1",
            "upgrade-insecure-requests": "1",
            "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
            "accept-encoding": "identity",
        }
        if not is_radio and request.headers.get("range"):
            headers["range"] = request.headers["range"]
        if not is_radio and request.headers.get("if-range"):
            headers["if-range"] = request.headers["if-range"]
        if parsed_url.netloc == config.get_self_netloc():
            headers["Authorization"] = config.get_basic_auth()
        # bilibili CDN 防盗链需要 Referer（精确匹配，避免误伤其他插件）
        if _is_bili_cdn(parsed_url.netloc):
            headers["referer"] = "https://www.bilibili.com"
            headers["origin"] = "https://www.bilibili.com"
        return headers

    async def close_session():
        if not session.closed:
            await session.close()

    try:
        # 复用download_file中的请求逻辑
        headers = gen_headers(parsed_url)
        safe_headers = {
            k: ("***" if k.lower() == "authorization" else v)
            for k, v in headers.items()
        }
        log.info(
            f"[proxy:{request_id}] initial GET url={url[:500]} headers={safe_headers}"
        )
        # 手动处理重定向，确保 bilibili CDN 重定向后仍携带 Referer
        resp = await session.get(url, headers=headers, allow_redirects=False)
        max_redirects = 5
        redirect_count = 0
        while (
            resp.status in (301, 302, 303, 307, 308) and redirect_count < max_redirects
        ):
            redirect_url = resp.headers.get("Location", "")
            log.info(
                f"[proxy:{request_id}] redirect#{redirect_count + 1} status={resp.status} from={resp.url} to={redirect_url[:500]}"
            )
            if not redirect_url:
                break
            await resp.release()
            redirect_count += 1
            import urllib.parse as _urlparse

            resolved_redirect_url = _urlparse.urljoin(str(resp.url), redirect_url)
            redirect_parsed = _urlparse.urlparse(resolved_redirect_url)
            redirect_headers = gen_headers(redirect_parsed)
            safe_redirect_headers = {
                k: ("***" if k.lower() == "authorization" else v)
                for k, v in redirect_headers.items()
            }
            log.info(
                f"[proxy:{request_id}] redirect target resolved={resolved_redirect_url[:500]} netloc={redirect_parsed.netloc} headers={safe_redirect_headers}"
            )
            resp = await session.get(
                resolved_redirect_url, headers=redirect_headers, allow_redirects=False
            )

        log.info(
            f"[proxy:{request_id}] final response status={resp.status} resp_url={str(resp.url)[:500]} content_type={resp.headers.get('Content-Type', '')} content_length={resp.headers.get('Content-Length', '')}"
        )
        if resp.status not in (200, 206):
            await close_session()
            status_exc = ValueError(f"服务器返回状态码: {resp.status}")
            raise HTTPException(
                status_code=resp.status, detail=f"下载失败，状态码: {resp.status}"
            ) from status_exc

        # 后续逻辑以实际最终响应 URL 为准，避免相对跳转后仍沿用初始 URL
        import urllib.parse

        parsed_url = urllib.parse.urlparse(str(resp.url))
        url = str(resp.url)

        # 提取文件名，根据URL扩展名智能判断
        filename = parsed_url.path.split("/")[-1].split("?")[0]
        content_type = resp.headers.get("Content-Type", "").lower()

        # 判断是否为 m3u8 文件
        is_m3u8 = (
            url.lower().endswith(".m3u8")
            or "mpegurl" in content_type
            or "m3u8" in content_type
        )
        log.info(
            f"[proxy:{request_id}] filename={filename!r} is_m3u8={is_m3u8} parsed_netloc={parsed_url.netloc}"
        )

        if not filename:
            # 根据URL扩展名或Content-Type设置默认文件名
            path_lower = parsed_url.path.lower()
            if path_lower.endswith(".m3u8") or is_m3u8:
                filename = "stream.m3u8"
            elif path_lower.endswith(".m3u"):
                filename = "stream.m3u"
            else:
                filename = "output.mp3"

        # 如果是 m3u8 文件，需要处理内容，将相对路径替换为代理 URL
        if is_m3u8:
            try:
                # 读取完整的 m3u8 内容
                m3u8_content = await resp.text()
                await close_session()
                log.info(
                    f"[proxy:{request_id}] processing m3u8 len={len(m3u8_content)} base_url={url[:500]}"
                )

                # 处理 m3u8 内容，替换资源 URL
                processed_content = _process_m3u8_content(m3u8_content, url, is_radio)
                log.info(
                    f"[proxy:{request_id}] m3u8 processed len={len(processed_content)} filename={filename}"
                )

                # 返回处理后的内容
                return Response(
                    content=processed_content,
                    media_type="application/vnd.apple.mpegurl",
                    headers={"Content-Disposition": f'inline; filename="{filename}"'},
                )
            except Exception as e:
                log.exception(f"[proxy:{request_id}] 处理 m3u8 文件失败: {e}")
                # 失败时返回原始内容
                await close_session()
                raise

        # 非 m3u8 文件，使用流式传输
        async def stream_generator():
            total_bytes = 0
            try:
                async for data in resp.content.iter_chunked(4096):
                    total_bytes += len(data)
                    yield data
            except Exception as e:
                log.exception(
                    f"[proxy:{request_id}] stream_generator error after {total_bytes} bytes: {e}"
                )
                raise
            finally:
                log.info(
                    f"[proxy:{request_id}] stream finished total_bytes={total_bytes} resp_url={str(resp.url)[:500]}"
                )
                await close_session()

        response_headers = {"Content-Disposition": f'inline; filename="{filename}"'}
        for header in (
            "Content-Length",
            "Content-Range",
            "Accept-Ranges",
            "ETag",
            "Last-Modified",
        ):
            if resp.headers.get(header):
                response_headers[header] = resp.headers[header]
        return StreamingResponse(
            stream_generator(),
            status_code=resp.status,
            media_type=resp.headers.get("Content-Type", "audio/mpeg"),
            headers=response_headers,
            background=BackgroundTask(close_session),
        )

    except aiohttp.ClientConnectionError as e:
        log.exception(f"[proxy:{request_id}] ClientConnectionError: {e}")
        await close_session()
        raise HTTPException(status_code=502, detail=f"连接错误: {str(e)}") from e
    except asyncio.TimeoutError as e:
        log.exception(f"[proxy:{request_id}] TimeoutError: {e}")
        await close_session()
        raise HTTPException(status_code=504, detail="下载超时") from e
    except Exception as e:
        log.exception(f"[proxy:{request_id}] unhandled proxy error: {e}")
        await close_session()
        raise HTTPException(status_code=500, detail=f"发生错误: {str(e)}") from e


async def _transcode_mp3(url):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="音频转码不可用")
    try:
        process = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-rw_timeout",
            "6000000",
            "-protocol_whitelist",
            "http,https,tcp,tls,crypto",
            "-i",
            url,
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            "-f",
            "mp3",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        raise HTTPException(status_code=503, detail="音频转码不可用") from exc

    async def close_process():
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()

    try:
        first = await asyncio.wait_for(process.stdout.read(4096), timeout=15)
        if not first:
            await close_process()
            raise HTTPException(status_code=502, detail="无法转码音频")
    except BaseException:
        await close_process()
        raise

    async def stream():
        try:
            yield first
            while data := await process.stdout.read(65536):
                yield data
        finally:
            await close_process()

    return StreamingResponse(
        stream(), media_type="audio/mpeg", background=BackgroundTask(close_process)
    )


@router.get("/proxy-mp3/{token}")
async def proxy_transcoded_mp3(token: str):
    cached = get_proxy_token(token)
    if cached is None:
        raise HTTPException(status_code=404, detail="token 已过期或不存在")
    url, is_radio = cached
    if is_radio:
        raise HTTPException(status_code=400, detail="电台不支持此转码方式")
    _, url = xiaomusic.music_library.expand_self_url(url)
    return await _transcode_mp3(url)


@router.get("/proxy/{type}", summary="类型化代理接口")
async def proxy_with_type(
    request: Request, type: str, urlb64: str = "", token: str = "", transcode: str = ""
):
    """支持路径参数的代理接口

    Args:
        type: 类型，music 或 radio
        urlb64: Base64编码的URL
    """
    if type not in ("music", "radio"):
        raise HTTPException(status_code=400, detail="type 参数必须是 music 或 radio")
    if transcode and (type != "music" or transcode != "mp3" or not token):
        raise HTTPException(status_code=400, detail="无效的音频转码请求")

    is_radio = type == "radio"

    # token 短链模式
    if token:
        cached = get_proxy_token(token)
        if cached is None:
            raise HTTPException(status_code=404, detail="token 已过期或不存在")
        real_url, is_radio = cached
        if transcode:
            if is_radio:
                raise HTTPException(status_code=400, detail="电台不支持此转码方式")
            _, real_url = xiaomusic.music_library.expand_self_url(real_url)
            return await _transcode_mp3(real_url)
        # 不删除 token，允许音箱和 ffprobe 多次请求同一首歌
        import base64 as _b64

        urlb64 = _b64.b64encode(real_url.encode("utf-8")).decode("utf-8")

    return await _proxy_handler(urlb64, is_radio=is_radio, request=request)


@router.get("/proxy", summary="基于正常下载逻辑的代理接口")
async def proxy(request: Request, urlb64: str):
    """代理接口（向后兼容）

    Args:
        urlb64: Base64编码的URL
    """
    return await _proxy_handler(urlb64, is_radio=False, request=request)
