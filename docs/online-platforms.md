# QQ 音乐与网易云音乐在线播放

XiaoMusic 提供独立的在线平台页面：访问 `/platforms`，分别扫码登录 QQ 音乐和网易云音乐，然后搜索歌曲并选择小爱音箱播放。该功能只解析短时播放 URL，不会把在线歌曲下载到本地曲库。

## 上游项目来源（已核对）

| 平台 | 上游项目 | 说明 |
|---|---|---|
| QQ 音乐 | [yakult-green-tea/qq-music-api](https://github.com/yakult-green-tea/qq-music-api) | 与截图中的仓库一致。非官方 QQ 音乐 API，支持 QQ 音乐 App 扫码登录、搜索和播放链接；默认端口 3200。当前 Docker 构建固定使用 npm 包 `@yakult-green-tea/qq-music-api@3.3.9`。 |
| 网易云音乐 | [Binaryify/NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi) | 与截图中的仓库名称一致。该 GitHub 仓库目前已归档；仓库首页指向作者的 [GitLab 上游项目](https://gitlab.com/Binaryify/neteasecloudmusicapi)。Docker Compose 使用 Binaryify 发布的 `binaryify/netease_cloud_music_api` 镜像，默认端口 3000。 |

以上均为社区维护的非官方接口，不属于腾讯或网易官方服务。第三方接口可能因平台策略变化而失效，请留意上游项目的版本与公告。

## 一键启动（Docker Compose）

仓库根目录执行：

```bash
docker compose up -d --build
```

Compose 会一起启动三个容器：

- `xiaomusic`：主程序，网页端口映射为 `58090:8090`
- `qq-music-api`：基于上游 npm 包 3.3.9 构建，容器内端口 3200
- `netease-api`：Binaryify 网易云 API 镜像，容器内端口 3000

三个容器加入同一个 `music-net` 网络。XiaoMusic 已自动配置为访问 `http://qq-music-api:3200` 和 `http://netease-api:3000`，不需要额外填写 API 地址。Compose 服务均指定 `linux/amd64`。

打开：

```text
http://<服务器地址>:58090/platforms
```

### QQ 登录会话持久化（推荐）

QQ API 支持通过 `QQ_SESSION_SECRET` 加密保存登录会话。首次启动前，在仓库根目录创建 `.env` 文件，设置一个长期固定的随机密钥（至少 32 字节），例如：

```dotenv
QQ_SESSION_SECRET=请替换为你自己生成的至少32字节随机密钥
```

可用以下命令生成密钥：

```bash
openssl rand -hex 32
```

之后启动或更新容器时保持该密钥不变。QQ API 的设备身份和会话文件保存在 Docker 命名卷 `qq-music-auth` 中。若不设置密钥，服务仍可启动，但登录会话可能无法在容器重建后恢复，需要重新扫码。

### 常用命令

```bash
# 查看三个服务状态
docker compose ps

# 查看日志
docker compose logs -f xiaomusic qq-music-api netease-api

# 更新并重建
docker compose pull
docker compose up -d --build

# 停止服务（保留登录数据）
docker compose down
```

不要使用 `docker compose down -v`，否则会删除 QQ 登录状态卷。

## API 适配说明

XiaoMusic 通过以下接口与服务通信：

- QQ 音乐：`/login/channels`、`/login/qr/key`、`/login/qr/create`、`/login/qr/check`、`/login/status`、`/search`、`/getMusicPlay/:songmid`
- 网易云音乐：`/login/qr/key`、`/login/qr/create`、`/login/qr/check`、`/login/status`、`/cloudsearch`、`/song/url`

不同上游版本的接口参数和返回结构可能变化；如上游升级导致登录、搜索或取链异常，需要同步更新 `xiaomusic/platform_music.py` 的适配逻辑。

## 重要说明

- 登录 Cookie 和会话凭据属于敏感信息，请勿提交到 Git、日志或公开服务；只使用自己信任的 API 服务。
- 播放链接可能过期；版权、会员、地区和曲目限制仍然适用。此功能不会绕过 DRM 或付费限制。
- 在线歌曲只获取播放 URL，不下载到本地曲库。本地下载/上传功能按项目配置禁用。
- 网易云上游 GitHub 仓库已归档，镜像和 GitLab 上游的更新节奏请自行留意。
