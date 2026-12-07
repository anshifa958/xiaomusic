# QQ 音乐与网易云音乐在线播放

XiaoMusic 新增独立的在线平台页面：访问 `/platforms`，分别扫码登录 QQ 音乐和网易云音乐，然后搜索歌曲并选择小爱音箱播放。该功能只解析短时播放 URL，不会把在线歌曲下载到本地曲库。

## API 服务

平台 API 由独立服务提供，XiaoMusic 不包含第三方平台 API 的实现。请自行部署可信任的 API 服务，并通过环境变量配置地址：

- `XIAOMUSIC_QQ_API_URL`：QQ 音乐 API 地址，默认 `http://qq-music-api:3200`
- `XIAOMUSIC_NETEASE_API_URL`：网易云音乐 API 地址，默认 `http://netease-api:3000`
- `XIAOMUSIC_CONF_PATH`：配置目录，平台 Cookie 保存在 `platform_auth/qq.json` 和 `platform_auth/netease.json`，文件权限为仅当前用户可读写。

示例（与 XiaoMusic 容器处于同一 Docker 网络时）：

```yaml
environment:
  XIAOMUSIC_QQ_API_URL: http://qq-music-api:3200
  XIAOMUSIC_NETEASE_API_URL: http://netease-api:3000
  XIAOMUSIC_CONF_PATH: /app/conf
volumes:
  - ./conf:/app/conf
```

QQ API 适配按 `/login/channels`、`/login/qr/key`、`/login/qr/create`、`/login/qr/check`、`/login/status`、`/search`、`/getMusicPlay/:songmid` 接口约定实现。网易云适配按 `/login/qr/key`、`/login/qr/create`、`/login/qr/check`、`/login/status`、`/cloudsearch`、`/song/url` 实现。不同 API fork 的参数和返回结构可能有差异，若使用的服务不兼容，需要按其文档调整适配器。

## 使用

1. 部署并确认两个 API 服务可从 XiaoMusic 容器访问。
2. 重新启动 XiaoMusic。
3. 打开 `http://<XiaoMusic 地址>:8090/platforms`。
4. 分别扫码登录，选择平台、搜索歌曲、选择设备并播放。

## 重要说明

- 第三方音乐 API 是社区维护项目，不是 QQ 音乐或网易云音乐官方接口，稳定性和隐私保护取决于你部署的服务。
- 登录 Cookie 属于敏感凭据，不要提交到 Git、日志或公开服务；请只使用自己控制的 API 服务。
- 播放链接可能过期；版权、会员、地区和曲目限制仍然适用。此功能不会绕过 DRM 或付费限制。
- 本地下载开关默认设为禁用；本地音乐播放与设备控制的既有能力仍保留。
