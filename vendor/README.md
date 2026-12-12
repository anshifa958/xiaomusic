# Bundled music APIs

The unified image builds from the copies in this directory rather than fetching
either API implementation from its upstream repository or package registry.
Their runtime dependencies are still installed from npm during the build.

- `qq-music-api`: published npm package `@yakult-green-tea/qq-music-api` version
  3.3.9, including its upstream license and attribution. Its Node.js route
  manifest is limited to authentication, search, song detail, playback and
  playlists. Unreferenced route operations, TypeScript types and ESM output
  are omitted.
- `netease-api`: `NeteaseCloudMusicApiEnhanced/api-enhanced`, commit
  `11a015de74234c6148b04805637c5e3ce0899da8` (formerly tagged `v4.42.0`),
  including its upstream license. Only the routes needed by XiaoMusic and their
  internal registration helpers are retained. The static site, development
  files and unrelated routes are omitted; four unused direct dependencies
  (`gzip`, `music-metadata`, `xml2js`, `yargs`) are removed. `jsdom` remains
  because the token registration helpers need it. Song URL unblocking and file
  uploads are not used by XiaoMusic, so those paths and their dependencies are
  also removed.

Update these copies deliberately and test login, search, playlists, and playback
before publishing a new image.
