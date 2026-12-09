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

在完整仓库目录中执行，构建机器需要访问镜像仓库、GitHub 和 npm/pnpm：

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
docker compose up -d --build
docker compose ps
```

在局域网访问 `http://<服务器地址>:58090/static/default/index.html`。音箱控制与 QQ/网易云音乐在同一页面，独立在线音乐页面仍可通过 `/platforms` 访问。默认播放器中原本的本地曲库选择、收藏、搜索、定时和旧在线搜索入口已从界面隐藏；音量、测试、设置和播放控制区保留。

播放器原有控制按钮与在线单曲/歌单的暂停、继续、切歌和播放进度并非全部已联动；请按实际设备和场景验证。

### 数据与迁移

- `conf/`：XiaoMusic 配置及网易云登录状态；
- `music/`：音乐目录；
- `qq-music-auth/`：QQ 设备身份及加密登录会话；
- `.env`：QQ 会话加密密钥。

迁移前停止服务并安全备份这四项；保持目录权限与密钥一致。不要将它们提交到 GitHub、公开分享或写入日志。切换旧版三容器部署时，应先在备份后用旧 Compose 停止服务，避免容器名称或 58090 端口冲突。源码文件按 Compose 配置只读挂载，更新项目或基础镜像时须核对版本兼容性。

## 常用命令

```bash
docker compose ps
docker compose logs -f xiaomusic
docker compose up -d --build
docker compose down
```

QQ 单曲与语音点歌、QQ 在线歌单优先请求 MP3，并由 XiaoMusic 代理播放以兼容部分小爱音箱；网易云保持原播放方式。QQ 音频直连问题尚未确认解决。歌曲能否播放仍受平台账号、内容授权和地区等条件限制。
