"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.serverlessPathOf = exports.sharedRoutes = exports.routeManifest = void 0;
const getMusicPlay_1 = require("./operations/getMusicPlay");
const getOwnedPlaylistSongs_1 = require("./operations/getOwnedPlaylistSongs");
const getSongInfo_1 = require("./operations/getSongInfo");
const getUserPlaylist_1 = require("./operations/getUserPlaylist");
const loginChannels_1 = require("./operations/loginChannels");
const loginStatus_1 = require("./operations/loginStatus");
const logout_1 = require("./operations/logout");
const qrCheck_1 = require("./operations/qrCheck");
const qrCreate_1 = require("./operations/qrCreate");
const qrKey_1 = require("./operations/qrKey");
const searchCatalog_1 = require("./operations/searchCatalog");
// Online-only XiaoMusic routes; other upstream API routes are excluded.
exports.routeManifest = [
    {
        name: 'qrKey',
        method: 'GET',
        path: '/login/qr/key',
        category: 'Login',
        handler: qrKey_1.qrKey,
        needsSecret: true,
    },
    {
        name: 'qrCreate',
        method: 'GET',
        path: '/login/qr/create',
        category: 'Login',
        handler: qrCreate_1.qrCreate,
        needsSecret: true,
    },
    {
        name: 'qrCheck',
        method: 'GET',
        path: '/login/qr/check',
        category: 'Login',
        handler: qrCheck_1.qrCheck,
        needsSecret: true,
    },
    {
        name: 'loginStatus',
        method: 'GET',
        path: '/login/status',
        category: 'Login',
        handler: loginStatus_1.loginStatus,
        needsSecret: true,
    },
    {
        name: 'loginChannels',
        method: 'GET',
        path: '/login/channels',
        category: 'Login',
        handler: loginChannels_1.loginChannels,
    },
    {
        name: 'logout',
        method: 'GET',
        path: '/logout',
        category: 'Login',
        handler: logout_1.logout,
        needsSecret: true,
    },
    {
        name: 'getUserPlaylist',
        method: 'GET',
        path: '/user/playlist',
        category: 'User',
        handler: getUserPlaylist_1.getUserPlaylist,
        needsSecret: true,
    },
    {
        name: 'getOwnedPlaylistSongs',
        method: 'GET',
        path: '/user/playlist-detail',
        category: 'User',
        handler: getOwnedPlaylistSongs_1.getOwnedPlaylistSongs,
        needsSecret: true,
    },
    { name: 'getSearch', method: 'GET', path: '/search', category: 'Search', handler: searchCatalog_1.getSearch },
    {
        name: 'getSongInfo',
        method: 'GET',
        path: '/getSongInfo/:songmid?/:songid?',
        serverlessPath: '/getSongInfo/:songmid/:songid?',
        category: 'Song',
        handler: getSongInfo_1.getSongInfo,
    },
    {
        name: 'getMusicPlay',
        method: 'GET',
        path: '/getMusicPlay/:songmid?',
        category: 'Song',
        handler: getMusicPlay_1.getMusicPlay,
        needsSecret: true,
    }
];
/** 两边都有的路由。只有 Node 有的旧路由在 3.3.5 都退役了，现在就是整张清单。 */
exports.sharedRoutes = exports.routeManifest;
/** Serverless 路由表里的写法。 */
const serverlessPathOf = (route) => route.serverlessPath ?? route.path;
exports.serverlessPathOf = serverlessPathOf;
