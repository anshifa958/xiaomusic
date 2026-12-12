# XiaoMusic 在线音箱版

这是基于 [hanxi/xiaomusic](https://github.com/hanxi/xiaomusic) 的精简分支：从 QQ 音乐或网易云音乐获取歌曲和歌单，将播放链接推送到小爱音箱。一个容器内运行 XiaoMusic 和两个音乐平台接口，首页直接进入播放器。

> QQ 音乐和网易云音乐接口来自社区项目，平台接口、账号权限、地区和音箱固件都会影响实际可播放内容。

## 功能

- **平台登录与搜索**：在首页分别扫码登录 QQ 音乐和网易云音乐。搜索框位于页面顶部，结果可点击播放或双击播放。
- **统一优先平台**：页面中的“优先音乐平台(含语音点歌)”同时用于手动搜索和未指定来源的语音点歌、歌手及歌单请求，设置保存在服务器。首选平台无结果、不可用或无法播放时会尝试另一个平台。语音中明确说出“QQ音乐”或“网易云”时使用指定平台。
- **在线歌单**：两个平台的歌单分列展示；进入某个歌单后可查看歌曲。播放其中一首时，程序会把完整歌单发送给音箱，并从所选歌曲开始播放。
- **音箱控制**：选择音箱后可播放、暂停、切歌、调整音量和播放模式。程序在推送歌单前优先读取音箱当前模式，并在无法读取或区分时使用保存的模式。进度跳转和音箱状态取决于设备与固件支持。
- **语音口令**：开启后，程序读取小爱音箱对话记录并处理点歌、歌单和控制指令。例如“播放晴天”“播放网易云晴天”“播放歌单我喜欢”“播放周杰伦的歌”。“播放音乐”或“播放每日推荐”走网易云每日推荐，不受优先平台设置影响。

本分支不提供本地音乐库扫描、歌曲下载、音频转码、独立 OnlineSearch 页面、M3U 转换和其他主题。程序仍使用临时目录保存语音提示等运行时文件。音频不会转码；音箱不支持的格式可能无法播放。

## 运行环境

- Docker 和 Docker Compose；当前精简镜像由 GitHub Actions 构建，架构为 `linux/amd64`。
- 可以访问 Xiaomi、小爱音箱、QQ 音乐及网易云音乐相关服务的网络。
- 小米账号和受支持的小爱音箱；音箱必须能访问本服务的地址和端口。

容器内包含三个进程：XiaoMusic（8090）、QQ 音乐 API（3200）和网易云音乐 API（3000）。后两个 API 仅在容器内部使用，不需要单独映射端口。任一进程退出时，容器会退出；建议配置 Docker 重启策略。

## Docker Compose 部署

从 [Releases](https://github.com/anshifa958/xiaomusic/releases) 选择经过验证的精简镜像，使用对应提交的 `slim-<完整提交哈希>` 标签。**仓库根目录原有 Compose 的 `latest` 指向主分支镜像；要部署本精简分支，请明确指定 `slim-` 标签。**

首次部署时创建目录：

```bash
mkdir -p conf music qq-music-auth
# QQ 接口以 UID/GID 1000 运行，需要能够写入此目录。
sudo chown 1000:1000 qq-music-auth
chmod 700 qq-music-auth
```

在部署目录创建 `.env`，将镜像标签替换为实际 Release 对应的完整提交哈希，并设置长期固定的 QQ 会话密钥：

```dotenv
XIAOMUSIC_IMAGE=ghcr.io/anshifa958/xiaomusic:slim-<完整提交哈希>
QQ_SESSION_SECRET=<至少32字节的随机密钥>
```

可用 `openssl rand -hex 32` 生成密钥。**已有部署或迁移时沿用原密钥**；更换密钥可能导致已保存的 QQ 登录会话无法恢复。

创建 `docker-compose.slim.yml`：

```yaml
services:
  xiaomusic:
    image: ${XIAOMUSIC_IMAGE:?请在.env中指定精简镜像标签}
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

启动并检查：

```bash
docker compose -f docker-compose.slim.yml config -q
docker compose -f docker-compose.slim.yml pull
docker compose -f docker-compose.slim.yml up -d
docker compose -f docker-compose.slim.yml ps
```

浏览器访问 `http://<服务器局域网地址>:58090/`。在“设置”中登录小米账号、选择音箱，并填写音箱可以访问到的服务地址和端口；然后在首页登录音乐平台。一个设备选择器同时用于播放器控制与在线歌曲、歌单播放。

## 配置与数据

| 位置 | 用途 |
| --- | --- |
| `conf/` | 小米账号与应用配置、音乐平台登录信息、优先平台和播放模式设置 |
| `qq-music-auth/` | QQ 音乐设备身份和加密会话 |
| `music/` | 语音提示等运行时临时文件目录，不作为本地音乐库扫描 |
| `.env` | 镜像标签和 QQ 会话密钥 |

迁移前安全备份这些目录与 `.env`，并保留目录权限和原会话密钥。它们可能包含登录信息，不应提交到代码仓库或公开分享。更新时先核对新镜像标签，再拉取并重建容器；旧镜像和 Compose 配置可作为回退依据。

默认平台初始为 QQ 音乐；更改后保存在 `conf/voice-preference.json`，对其他浏览器和语音请求同样生效。播放模式以音箱返回的顺序循环、单曲循环或随机播放为准，并保存在 `conf/platform-play-modes.json`，读取失败时使用保存的模式。

## 常用操作

```bash
# 查看运行状态和日志
docker compose -f docker-compose.slim.yml ps
docker compose -f docker-compose.slim.yml logs -f xiaomusic

# 修改 .env 中的镜像标签后更新
docker compose -f docker-compose.slim.yml pull
docker compose -f docker-compose.slim.yml up -d

# 停止并移除容器；绑定的数据目录仍保留
docker compose -f docker-compose.slim.yml down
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

精简分支的 GitHub Actions 工作流会构建并验证 `linux/amd64` 整合镜像，发布 `slim-<完整提交哈希>` 标签及对应的预发布镜像包。项目测试：

```bash
python -m unittest discover -s tests -v
```

仓库也包含上游保留的模块和工具；不应将它们视为本分支已支持的完整功能清单。

## 许可证

项目采用 [MIT License](LICENSE)，保留上游原作者的版权声明。内置音乐接口的来源、版权和许可证见 [第三方声明](THIRD_PARTY_NOTICES.md) 及各自的许可证文件。
