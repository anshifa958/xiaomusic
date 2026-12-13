# 定义构建参数，用于指定架构和基础镜像
ARG PYTHON_VERSION=3.14

# 根据不同架构选择对应的基础镜像
FROM python:${PYTHON_VERSION}-alpine AS base-linux-amd64
FROM python:${PYTHON_VERSION}-alpine AS base-linux-arm64
FROM python:${PYTHON_VERSION}-bookworm AS base-linux-arm-v7

FROM python:${PYTHON_VERSION}-alpine AS run-linux-amd64
FROM python:${PYTHON_VERSION}-alpine AS run-linux-arm64
FROM python:${PYTHON_VERSION}-bookworm AS run-linux-arm-v7

# Build audio-focused tools instead of installing the full multimedia stack.
FROM python:${PYTHON_VERSION}-alpine AS ffprobe-builder
RUN apk add --no-cache build-base curl lame-dev openssl-dev xz
WORKDIR /build/ffprobe
RUN curl -fsSLo ffmpeg.tar.xz https://ffmpeg.org/releases/ffmpeg-7.1.5.tar.xz \
    && echo 'c0649ef9edd4176b90459e92b636be18077ca898f24fe1a8dc60f3c5fd58cf718db9720bbe804c6f6894453e21c0625d706ea37d3523fcb40d61779763d7d965  ffmpeg.tar.xz' | sha512sum -c - \
    && tar -xf ffmpeg.tar.xz --strip-components=1 \
    && ./configure --prefix=/out --disable-autodetect --disable-everything \
        --disable-doc --disable-ffplay --enable-ffmpeg --enable-ffprobe \
        --disable-x86asm --enable-openssl --enable-libmp3lame --enable-network \
        --enable-protocol=http,https,tcp,tls,crypto,pipe \
        --enable-demuxer=mp3,mov,flac,ogg,wav,aac,ape,wv,asf,matroska,mpegts \
        --enable-parser=aac,aac_latm,mpegaudio,flac,opus,vorbis \
        --enable-decoder=aac,aac_latm,mp3,mp3float,flac,vorbis,opus,alac,ape,wavpack,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le \
        --enable-encoder=aac,flac,libmp3lame,pcm_s16le \
        --enable-muxer=mp3,adts,flac,wav,ipod \
        --enable-filter=anull,aformat,aresample,atrim,volume \
    && make -j2 ffmpeg ffprobe \
    && install -Dm755 ffmpeg /out/bin/ffmpeg \
    && install -Dm755 ffprobe /out/bin/ffprobe \
    && strip /out/bin/ffmpeg /out/bin/ffprobe \
    && install -Dm644 COPYING.LGPLv2.1 /out/licenses/COPYING.LGPLv2.1

FROM --platform=$BUILDPLATFORM alpine AS shelf
# 这里的逻辑是关键：接收标准的 TARGETPLATFORM (如 linux/amd64)
# 并将其转换为我们定义的别名格式 (如 linux-amd64)
ARG TARGETPLATFORM
RUN echo ${TARGETPLATFORM//\//-} > /platform_id

# 根据TARGETPLATFORM自动选择对应的builder阶段
ARG TARGETPLATFORM
FROM base-${TARGETPLATFORM//\//-} AS builder

# 安装构建依赖（根据基础镜像类型区分）
RUN if [ -f /etc/alpine-release ]; then \
        # Alpine系统依赖
        apk add --no-cache \
        build-base \
        nodejs \
        npm \
        zlib-dev \
        jpeg-dev \
        freetype-dev \
        lcms2-dev \
        openjpeg-dev \
        tiff-dev \
        libwebp-dev; \
    else \
        # Debian系统依赖
        apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        nodejs \
        npm \
        zlib1g-dev \
        libjpeg-dev \
        libfreetype6-dev \
        liblcms2-dev \
        libopenjp2-7-dev \
        libtiff5-dev \
        libwebp-dev \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# 安装PDM
RUN pip install -U pdm
ENV PDM_CHECK_UPDATE=false

WORKDIR /app
COPY pyproject.toml README.md package.json ./
COPY LICENSE THIRD_PARTY_NOTICES.md /licenses/xiaomusic/

# 安装Python和Node.js依赖
RUN pdm install --prod --no-editable -v
RUN npm install --loglevel=verbose
# Documentation and developer-only JavaScript artifacts are unnecessary at runtime.
# Keep license, notice and attribution files for bundled dependencies.
RUN find /app/.venv /app/node_modules -type f \
    \( -iname '*.md' -o -iname '*.d.ts' -o -iname '*.map' \) \
    ! -iname 'license*' ! -iname 'licence*' ! -iname 'notice*' \
    ! -iname 'copying*' ! -iname 'attribution*' -delete

# 复制应用代码
COPY xiaomusic/ ./xiaomusic/
COPY plugins/ ./plugins/
COPY holiday/ ./holiday/
COPY xiaomusic.py .

# -------------------------- 运行阶段 --------------------------
# 根据TARGETPLATFORM自动选择对应的runner阶段
ARG TARGETPLATFORM
FROM run-${TARGETPLATFORM//\//-} AS runner
COPY --from=builder /licenses/xiaomusic /licenses/xiaomusic
COPY --from=ffprobe-builder /out /tmp/ffprobe-build

# 安装运行时依赖（区分Alpine和Debian）
RUN if [ -f /etc/alpine-release ]; then \
        # Alpine运行时依赖
        apk add --no-cache \
        nodejs lame-libs \
        && install -Dm755 /tmp/ffprobe-build/bin/ffprobe /usr/local/bin/ffprobe \
        && install -Dm755 /tmp/ffprobe-build/bin/ffmpeg /usr/local/bin/ffmpeg; \
    else \
        # Debian运行时依赖
        apt-get update && apt-get install -y --no-install-recommends \
        nodejs ffmpeg \
        && rm -rf /var/lib/apt/lists/*; \
    fi \
    && mkdir -p /licenses/ffprobe \
    && cp /tmp/ffprobe-build/licenses/COPYING.LGPLv2.1 /licenses/ffprobe/ \
    && rm -rf /tmp/ffprobe-build

# 设置工作目录
WORKDIR /app

# 从构建阶段复制产物
COPY --from=builder /app/.venv ./.venv
COPY --from=builder /app/node_modules ./node_modules/
COPY --from=builder /app/xiaomusic/ ./xiaomusic/
COPY --from=builder /app/plugins/ ./plugins/
COPY --from=builder /app/holiday/ ./holiday/
COPY --from=builder /app/xiaomusic.py .
COPY --from=builder /app/xiaomusic/__init__.py /base_version.py
COPY --from=builder /app/package.json .

RUN touch /app/.dockerenv

# 设置卷和暴露端口
VOLUME /app/conf
VOLUME /app/music
EXPOSE 8090

# 设置环境变量
ENV TZ=Asia/Shanghai
ENV PATH=/app/.venv/bin:/usr/local/bin:$PATH

# 直接启动xiaomusic应用
CMD ["/app/.venv/bin/python3", "/app/xiaomusic.py"]
