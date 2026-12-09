# QQ 音乐与网易云音乐在线播放

本分支通过一个 Docker 容器运行 XiaoMusic、QQ 音乐 API 和网易云音乐 API。音箱控制与在线音乐整合在默认播放器页面中；音频不会被下载到本地曲库。

## 服务与上游

| 服务 | 来源 | 容器内地址 |
|---|---|---|
| XiaoMusic | 本项目镜像 | 8090 |
| QQ 音乐 API | [yakult-green-tea/qq-music-api](https://github.com/yakult-green-tea/qq-music-api)，npm 版本 3.3.9 | 127.0.0.1:3200 |
| 网易云音乐 API | [NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced)，v4.42.0 | 127.0.0.1:3000 |

两个音乐 API 是社区维护的非官方服务。Docker Compose 仅向主机发布 `58090:8090`；各进程在同一容器内运行。任一服务异常退出时，容器退出并由 Docker 的重启策略处理。

## 部署

将仓库中的 `docker-compose.yml` 保存到项目目录。GitHub Actions 构建并发布整合镜像，飞牛仅需访问 GitHub Container Registry：

```bash
# 首次部署前，创建各持久化目录。
mkdir -p conf music qq-music-auth

# QQ 音乐 API 在容器内以 UID/GID 1000 运行，需能写入该目录。
sudo chown 1000:1000 qq-music-auth
chmod 700 qq-music-auth
```

首次部署前在仓库根目录创建 `.env`，设置长期固定的随机密钥：

```dotenv
QQ_SESSION_SECRET=请替换为你自己生成的至少32字节随机密钥
```

可用 `openssl rand -hex 32` 生成。**已有部署或迁移时，不要覆盖已有的 `.env` 或重新生成密钥**，否则已保存的 QQ 登录会话可能无法恢复。

```bash
docker compose config -q
docker compose pull
docker compose up -d
docker compose ps
```

在局域网访问 `http://<服务器地址>:58090/static/default/index.html`。音箱控制与 QQ/网易云音乐在同一页面，独立在线音乐页面仍可通过 `/platforms` 访问。默认播放器中原本的本地曲库选择、收藏、搜索、定时和旧在线搜索入口已从界面隐藏；音量、测试、设置和播放控制区保留。

播放区控制 QQ 音乐和网易云在线队列，支持播放、暂停、停止、切歌、播放模式和拖动进度。进度跳转会读取音箱返回的位置确认，不同设备和固件可能存在差异。对小爱说“播放音乐”时默认播放网易云每日推荐；指定歌曲、歌手或歌单时按指定内容搜索。歌曲推送会尝试通过歌名和歌手匹配小米曲库，用于在小爱 App 显示歌曲信息；小米曲库没有匹配项时可能仍显示默认信息。

### 数据与迁移

- `conf/`：XiaoMusic 配置及网易云登录状态；
- `music/`：音乐目录；
- `qq-music-auth/`：QQ 设备身份及加密登录会话；
- `.env`：QQ 会话加密密钥。

迁移前停止服务并安全备份这四项；保持目录权限与密钥一致。不要将它们提交到 GitHub、公开分享或写入日志。切换旧版三容器部署时，应先在备份后用旧 Compose 停止服务，避免容器名称或 58090 端口冲突。程序代码包含在镜像中，不挂载源码；更新时拉取新镜像并重建容器。

## 常用命令

```bash
docker compose ps
docker compose logs -f xiaomusic
docker compose pull
docker compose up -d
docker compose down
```

QQ 单曲与语音点歌、QQ 在线歌单优先请求 MP3，并由 XiaoMusic 代理播放以兼容部分小爱音箱；网易云保持原播放方式。QQ 音频直连问题尚未确认解决。歌曲能否播放仍受平台账号、内容授权和地区等条件限制。

GitHub Actions 会将整合镜像发布为 `ghcr.io/anshifa958/xiaomusic:latest`，并更新 `main` Release 的 `xiaomusic-main-amd64.tar` 附件。该附件包含 `latest` 和对应提交的 `sha-` 标签。Release 的 `main` 标签不随附件更新而移动。
