"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.collectSongListPages = exports.songIdOf = exports.songsOf = exports.hasMoreOf = exports.SONG_LIST_MAX_PAGES = exports.SONG_LIST_PAGE_SIZE = void 0;
const values_1 = require("../../util/values");
// src/services/songLists/songListPages.ts
//
// 按 `song_begin` 一页页读完一张歌单（`uniform_get_Dissinfo`）的停止规则。带凭据读算法歌单和匿名读公开歌单
// 都用它，只依赖 `util/values`，Node 与 serverless 共用。上游的 `hasmore` 不可全信：空页、读满
// `total_song_num`、整页都是读过的歌、或读到页数上限都会停。
/** 实测一页 1000 首可以一次读完 761 首的歌单；再多就续页。 */
exports.SONG_LIST_PAGE_SIZE = 1000;
exports.SONG_LIST_MAX_PAGES = 10;
const hasMoreOf = (page) => page.hasmore === true || (0, values_1.numberOf)(page.hasmore) === 1;
exports.hasMoreOf = hasMoreOf;
const songsOf = (data) => Array.isArray(data.songlist) ? data.songlist : [];
exports.songsOf = songsOf;
const songIdOf = (value) => {
    const song = (0, values_1.dictionaryOf)(value);
    return (0, values_1.identifierOf)(song.mid ?? song.songmid ?? song.id ?? song.songid);
};
exports.songIdOf = songIdOf;
const collectSongListPages = async (readPage, pageSize = exports.SONG_LIST_PAGE_SIZE, maxPages = exports.SONG_LIST_MAX_PAGES) => {
    const first = await readPage(0, pageSize);
    const songs = [...(0, exports.songsOf)(first)];
    const seen = new Set(songs.map(exports.songIdOf).filter(Boolean));
    const total = (0, values_1.numberOf)(first.total_song_num);
    const readAll = () => total !== undefined && songs.length >= total;
    let last = first;
    let pages = 1;
    let repeatedPage = false;
    for (let page = 1; page < maxPages; page += 1) {
        if (!(0, exports.hasMoreOf)(last) || (0, exports.songsOf)(last).length === 0 || readAll())
            break;
        last = await readPage(songs.length, pageSize);
        pages += 1;
        const pageSongs = (0, exports.songsOf)(last);
        // 上游不理 song_begin、整页都是读过的歌：不接上去，也不再往下读。
        // 认不出身份的歌一律当成新的，不拿来判断重复。
        const repeated = pageSongs.every((song) => {
            const id = (0, exports.songIdOf)(song);
            return id !== '' && seen.has(id);
        });
        if (pageSongs.length > 0 && repeated) {
            repeatedPage = true;
            break;
        }
        for (const song of pageSongs) {
            const id = (0, exports.songIdOf)(song);
            if (id)
                seen.add(id);
        }
        songs.push(...pageSongs);
    }
    // 停在上限、空页或重复页时如实标成没读完，而不是照搬最后一页的 hasmore。
    const complete = readAll() || !(0, exports.hasMoreOf)(last);
    const stopReason = complete
        ? undefined
        : repeatedPage
            ? 'repeated-page'
            : (0, exports.songsOf)(last).length === 0
                ? 'empty-page'
                : 'limit';
    return {
        first,
        songs,
        pages,
        complete,
        ...(stopReason ? { stopReason } : {}),
        ...(total === undefined ? {} : { upstreamTotal: total }),
    };
};
exports.collectSongListPages = collectSongListPages;
