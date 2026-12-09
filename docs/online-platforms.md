# QQ 音乐与网易云音乐在线播放

XiaoMusic 提供在线平台页面：访问 `/platforms`，分别扫码登录 QQ 音乐和网易云音乐，然后搜索歌曲并选择小爱音箱播放。只解析短时播放 URL，不会把在线歌曲下载到本地曲库。

## 上游项目来源

| 平台 | 上游项目 | 部署版本 |
|---|---|---|
| QQ 音乐 | [yakult-green-tea/qq-music-api](https://github.com/yakult-green-tea/qq-music-api) | npm `@yakult-green-tea/qq-music-api@3.3.9`，端口 3200 |
| 网易云音乐 | [NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced) | `v4.42.0`，端口 3000 |

网易云服务统一使用 [NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced) 上游项目，当前固定构建 `v4.42.0`。运行环境要求 Node.js 22 或更高版本，推荐使用 pnpm。该项目由社区维护，是非官方接口，并非网易官方服务。

## 一键启动（Docker Compose）

在仓库根目录执行：

```bash
docker compose up -d --build
```

Compose 会一起启动三个容器：

- `xiaomusic`：主程序，网页端口映射为 `58090:8090`
- `qq-music-api`：QQ 音乐 API，容器内端口 3200
- `netease-api`：网易云 API Enhanced v4.42.0，容器内端口 3000

网易云容器在首次构建时会从上游 GitHub 克隆 `v4.42.0` 并安装生产依赖，因此构建机器需要能访问 GitHub 和 npm/pnpm registry。三个容器在 `music-net` 网络中通信。XiaoMusic 已配置 `http://qq-music-api:3200` 和 `http://netease-api:3000`，不需要另外填写 API 地址。所有服务指定 `linux/amd64`。

访问：

```text
http://<服务器地址>:58090/platforms
```

### QQ 登录会话持久化

QQ API 支持通过 `QQ_SESSION_SECRET` 加密保存登录会话。首次启动前，在仓库根目录创建 `.env` 文件，设置长期固定的随机密钥：

```dotenv
QQ_SESSION_SECRET=请替换为你自己生成的至少32字节随机密钥
```

生成密钥：

```bash
openssl rand -hex 32
```

QQ 设备身份和会话文件保存在项目目录 `./qq-music-auth` 中。该目录已由 Git 忽略，更新或迁移时请连同 `.env` 保留，并保持密钥不变。

### 网易云登录状态

网易云 API Enhanced 的二维码登录使用 `/login/qr/key`、`/login/qr/create` 和 `/login/qr/check`。扫码成功返回的 Cookie 由 XiaoMusic 保存到 `./conf/platform_auth/netease.json` 对应的配置目录，并在后续请求中传给 API。请保护 `conf` 目录，不要公开或提交其中的凭据文件。

### 常用命令

```bash
# 查看服务状态
docker compose ps

# 查看日志
docker compose logs -f xiaomusic qq-music-api netease-api

# 更新并重建（包含两个 API 容器）
docker compose up -d --build

# 停止服务，保留登录数据
docker compose down
```

不要公开或提交 `.env`、`conf` 和 `qq-music-auth`；迁移前停止服务并安全备份这些目录及密钥。

## 网易云 API 适配

当前 XiaoMusic 对接 API Enhanced 的接口：

- 登录二维码 Key：`GET /login/qr/key`
- 创建二维码图片：`GET /login/qr/create?key=...&qrimg=true`
- 轮询扫码状态：`GET /login/qr/check?key=...`
- 登录状态：`GET /login/status`
- 搜索歌曲：`GET /cloudsearch?keywords=...&type=1`
- 获取播放地址：优先 `GET /song/url/v1?id=...&level=exhigh`，若无可用 URL 则回退 `GET /song/url?id=...&br=320000`

播放流程不会启用上游的 `unblock` 参数，不尝试绕过版权、会员或地区限制。播放 URL 可能过期，且部分歌曲可能因账号权限或版权限制无法获取。

## 重要说明

- QQ 和网易云 API 都是社区维护的非官方服务，接口可能随上游版本或音乐平台策略变化。
- Cookie 和登录会话属于敏感凭据，请保护配置目录并避免将其写入日志、截图或公开仓库。
- 在线播放只获取播放 URL，不下载歌曲到本地曲库。
- 网易云 API Enhanced 上游版本固定为 `v4.42.0`，升级时应先核对登录、搜索和播放接口，再更新 Dockerfile 标签。

### 小爱音箱播放兼容性

QQ 单曲优先请求 320 kbps MP3，无可用链接时尝试 128 kbps，并通过 XiaoMusic 的音频代理播放，适配部分小爱音箱。网易云保持原播放方式。Compose 将在线页面、平台服务和路由源码以只读方式挂载到容器；更新项目或镜像时请一起检查版本兼容性。