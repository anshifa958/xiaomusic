# XiaoMusic 在线音箱版

这是基于 [hanxi/xiaomusic](https://github.com/hanxi/xiaomusic) 的精简版本：从 QQ 音乐或网易云音乐获取歌曲和歌单，将播放链接推送到小爱音箱。一个容器内运行 XiaoMusic 和两个音乐平台接口，首页直接进入播放器。

> QQ 音乐和网易云音乐接口来自社区项目，平台接口、账号权限、地区和音箱固件都会影响实际可播放内容。

## 功能

- **平台登录与搜索**：在首页分别扫码登录 QQ 音乐和网易云音乐。搜索框位于页面顶部，结果可点击播放或双击播放。
- **统一优先平台**：页面中的“优先音乐平台(含语音点歌)”同时用于手动搜索和未指定来源的语音点歌、歌手及歌单请求，设置保存在服务器。首选平台无结果、不可用或无法播放时会尝试另一个平台。语音中明确说出“QQ音乐”或“网易云”时使用指定平台。
- **在线歌单**：两个平台的歌单分列展示；进入某个歌单后可查看歌曲。播放其中一首时，程序会把完整歌单发送给音箱，并从所选歌曲开始播放。
- **音箱控制**：选择音箱后可播放、暂停、切歌、调整音量和播放模式。程序在推送歌单前优先读取音箱当前模式，并在无法读取或区分时使用保存的模式。进度跳转和音箱状态取决于设备与固件支持。
- **语音口令**：开启后，程序读取小爱音箱对话记录并处理点歌、歌单和控制指令。例如“播放晴天”“播放网易云晴天”“播放歌单我喜欢”“播放周杰伦的歌”。“播放音乐”或“播放每日推荐”走网易云每日推荐，不受优先平台设置影响。

本分支不提供本地音乐库扫描、歌曲下载、独立 OnlineSearch 页面、M3U 转换和其他主题。程序仍使用临时目录保存语音提示等运行时文件。音箱不支持的在线音频会实时转码，不保存歌曲文件。

## 运行环境

- Docker 和 Docker Compose；当前精简镜像由 GitHub Actions 构建，架构为 `linux/amd64`。
- 可以访问 Xiaomi、小爱音箱、QQ 音乐及网易云音乐相关服务的网络。
- 小米账号和受支持的小爱音箱；音箱必须能访问本服务的地址和端口。

容器内包含三个进程：XiaoMusic（8090）、QQ 音乐 API（3200）和网易云音乐 API（3000）。后两个 API 仅在容器内部使用，不需要单独映射端口。任一进程退出时，容器会退出；建议配置 Docker 重启策略。

## Docker Compose 部署

主分支最新镜像为 **`ghcr.io/anshifa958/xiaomusic:latest`**，支持 `linux/amd64`。每次主分支构建成功后，`latest` 会指向新镜像；已经运行的容器不会自动更新，需要手动拉取并重建。

如需固定版本，可以使用 `ghcr.io/anshifa958/xiaomusic:sha-<完整提交哈希>`。具体提交可在 [GitHub Actions](https://github.com/anshifa958/xiaomusic/actions/workflows/docker-publish.yml) 或 [Releases](https://github.com/anshifa958/xiaomusic/releases) 查看。以下示例使用 `latest`。

### 1. 创建部署目录

以下以 Linux / fnOS 为例，路径仅供参考。fnOS 可通过 SSH 执行；若使用其他系统，请将 `/vol1/docker-projects/xiaomusic` 换成 Docker 可以访问的本地目录。

```bash
mkdir -p /vol1/docker-projects/xiaomusic
cd /vol1/docker-projects/xiaomusic
mkdir -p conf music qq-music-auth
# QQ 接口以 UID/GID 1000 运行，需要能够写入此目录。
sudo chown 1000:1000 qq-music-auth
sudo chmod 700 qq-music-auth
```

已有部署应使用原来的数据目录和 `.env`，不要覆盖已有文件。若目录权限不允许当前用户操作，请使用有权限的账号执行。

### 2. 设置 QQ 会话密钥

在部署目录首次创建 `.env`。密钥需要长期保持不变；以下命令仅在文件不存在时生成一个随机值：

```bash
if [ ! -e .env ]; then
  umask 077
  secret=$(openssl rand -hex 32) && printf 'QQ_SESSION_SECRET=%s\n' "$secret" > .env
fi
```

如果系统没有 `openssl`，可以安装后执行，或自行在 `.env` 中设置至少 32 字节的随机密钥。**已有部署或迁移时沿用原密钥**；更换密钥可能导致已保存的 QQ 登录会话无法恢复。

### 3. 创建 Compose 文件

在部署目录创建 `compose.yaml`，内容如下：

```yaml
services:
  xiaomusic:
    image: ghcr.io/anshifa958/xiaomusic:latest
    container_name: xiaomusic
    restart: always
    platform: linux/amd64
    ports:
      - "58090:8090"
    environment:
      TZ: Asia/Shanghai
      XIAOMUSIC_CONF_PATH: /app/conf
      QQ_SESSION_SECRET: ${QQ_SESSION_SECRET:?请在.env中设置会话密钥}
    volumes:
      - ./conf:/app/conf
      - ./music:/app/music
      - ./qq-music-auth:/app/qq-auth
```

`58090:8090` 中，`58090` 是服务器对外端口；如已被占用，可改成例如 `58091:8090`。访问地址和应用设置中的端口也要随之修改。容器名 `xiaomusic` 需在本机唯一；已有同名容器时，先迁移现有 Compose 配置或改用其他容器名。

### 4. 拉取并启动

在 `compose.yaml` 所在目录执行：

```bash
docker compose config -q
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail=100 xiaomusic
```

如果当前账号没有 Docker 权限，可在相应命令前加 `sudo`。浏览器访问 `http://<服务器局域网地址>:58090/`，例如 `http://192.168.1.10:58090/`，地址请替换为自己的服务器 IP。

### 5. 登录与配置音箱

1. 打开首页的“设置”，配置小米账号并完成登录。
2. 在设置中填写音箱可以访问的服务器地址和端口。例如服务器 IP 为 `192.168.1.10`、映射端口为 `58090` 时，使用对应的局域网地址和端口；不要填写音箱自身的地址或容器内部的 `127.0.0.1`。
3. 返回首页，在设备选择器中选择小爱音箱。该选择器同时用于播放器和在线歌曲、歌单。
4. 在首页分别扫码登录 QQ 音乐、网易云音乐，选择优先平台后搜索歌曲或打开歌单。

如果需要语音点歌，在首页打开“语音口令”；音箱应与登录的小米账号关联。

## 配置与数据

| 位置 | 用途 |
| --- | --- |
| `conf/` | 小米账号与应用配置、音乐平台登录信息、优先平台和播放模式设置 |
| `qq-music-auth/` | QQ 音乐设备身份和加密会话 |
| `music/` | 语音提示等运行时临时文件目录，不作为本地音乐库扫描 |
| `.env` | QQ 会话密钥 |

迁移前安全备份这些目录与 `.env`，并保留目录权限和原会话密钥。它们可能包含登录信息，不应提交到代码仓库或公开分享。固定版本部署时，在 Compose 中指定完整提交标签，便于核对和回退。

默认平台初始为 QQ 音乐；更改后保存在 `conf/voice-preference.json`，对其他浏览器和语音请求同样生效。播放模式以音箱返回的顺序循环、单曲循环或随机播放为准，并保存在 `conf/platform-play-modes.json`，读取失败时使用保存的模式。

## 常用操作

```bash
# 进入部署目录后查看运行状态和日志
cd /vol1/docker-projects/xiaomusic
docker compose ps
docker compose logs -f xiaomusic

# 拉取主分支最新镜像并更新容器
docker compose pull
docker compose up -d
docker compose ps

# 停止并移除容器；绑定的数据目录仍保留
docker compose down
```

如页面显示旧布局，先刷新浏览器；如果音箱无法播放，检查设置中的服务地址是否能从音箱访问、平台是否登录，以及账号是否有该歌曲的播放权限。语音不响应时，检查首页“语音口令”开关、音箱绑定和小米账号状态。

## 接口

交互页面调用的主要 HTTP 接口如下。平台参数为 `qq` 或 `netease`，需要的认证遵循应用自身的 HTTP 认证配置。

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/voice-preference` | 获取手动搜索与语音共用的优先平台 |
| `PUT /api/voice-preference` | 设置优先平台，请求体例如 `{"provider":"netease"}` |
| `GET /api/platform/{provider}/status` | 查询平台连接和登录状态 |
| `POST /api/platform/{provider}/qr` | 创建平台登录二维码 |
| `GET /api/platform/{provider}/search?keyword=...` | 搜索歌曲 |
| `GET /api/platform/{provider}/playlists` | 获取在线歌单 |
| `GET /api/platform/{provider}/playlist/{playlist_id}` | 获取歌单歌曲 |
| `POST /api/platform/playlist/play` | 推送歌单；可通过 `song_id` 指定开始歌曲 |
| `POST /api/platform/play`、`POST /api/platform/control` | 播放单曲及控制在线队列 |

完整参数和其他接口可查看服务的 `/docs`。

## 源码与构建

QQ 音乐 API 和网易云 API 的固定版本已纳入 [`vendor/`](vendor/)，构建时不再拉取其上游源码；Python 和 Node.js 第三方依赖仍需从各自的包仓库安装。来源、版本及裁剪范围见 [vendor/README.md](vendor/README.md)。构建产物保留许可证和版权说明，普通依赖文档、源码映射与 TypeScript 声明不进入运行镜像。

主分支的 GitHub Actions 工作流构建并发布 `linux/amd64` 整合镜像，提供 `latest` 和 `sha-<完整提交哈希>` 标签，并更新 Release 中的镜像包。项目测试：

```bash
python -m unittest discover -s tests -v
```

仓库也包含上游保留的模块和工具；不应将它们视为本分支已支持的完整功能清单。

## 音乐平台与洛雪音源回落

QQ 音乐或网易云歌曲播放时，先尝试当前平台；无法取得完整播放地址时，搜索另一平台的同一首歌曲，严格核对歌名、歌手和可用时长；仍不可用时尝试洛雪音源。歌单中的每首歌曲都会独立取链。匹配结果不唯一时不会猜测。

程序启动后及每天北京时间凌晨 2:00，从 `pdone/lx-music-source` 的 `health-status` 读取状态，并下载 `main` 分支中标记为“可用”的音源；脚本初始化失败或下载失败时保留已有版本，上游不可访问时保留已有源。源文件和启用列表存放在 `conf/lx_sources`。上游健康检测不代表每首歌曲都可播放。

播放器首页的“音源”可查看上游状态、本机加载状态和本次运行中的最近取链结果，也可启停音源回落、自动更新或单个音源，并手动触发更新。设置保存在 `conf/lx_sources/settings.json`；最近取链结果保存在内存，重启后重新统计。

“全部测试”逐个调用已加载音源的取链函数，分别使用 QQ 音乐和网易云的固定歌曲检查能否获取直链并读取音频响应；不向音箱发送播放指令。每次音源更新检查成功后也会自动进行测试，结果按音源与平台分别展示，实测成功的源优先排序。结果保存在 `conf/lx_sources/test-results.json`，脚本更新后在新测试完成前标记为需要重测。单首样本成功不能代表全部歌曲均可播放。

播放时，按当前歌曲的平台优先尝试最近 24 小时实测成功的候选源，再尝试未测试或结果过期的源，最后尝试实测未成功的源；脚本改变后旧结果视为过期。同一优先级每次最多并发三个源，返回有效音频后即可播放。手动禁用的源不会参与。

同一播放来源内，优先尝试 FLAC，再尝试较低音质；请求 FLAC 时会检查实际音频头，防止来源返回其他格式。QQ、网易云和洛雪的播放链接均经本机代理发送给音箱。单曲和歌单在获取实际链接时检查音频格式，对未确认支持的格式实时转为 MP3；转码通过管道传输，不产生歌曲文件。转码流不提供固定长度和字节范围，音箱可能无法显示总时长或拖动进度。

歌曲有标称时长时，使用 FFprobe 测量实际音频时长；相差 60 秒或以上，或无法测量时，跳过该链接并尝试下一个来源。无标称时长的歌曲无法进行时长对比。

音源脚本在临时 Node 子进程中执行，不传递平台账号，Linux root 容器中使用非特权身份并启用 Node 权限限制；兼容性以实际测试为准。

## 许可证

项目采用 [MIT License](LICENSE)，保留上游原作者的版权声明。内置音乐接口的来源、版权和许可证见 [第三方声明](THIRD_PARTY_NOTICES.md) 及各自的许可证文件。
