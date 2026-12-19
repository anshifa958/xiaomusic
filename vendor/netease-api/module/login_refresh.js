const createOption = require('../util/option.js')

module.exports = async (query, request) => {
  const result = await request(
    '/api/login/token/refresh',
    {},
    createOption(query, 'weapi'),
  ).catch((result) => (result?.status ? result : { status: 502 }))
  const code = result.body?.code || result.status
  const body = { code }
  const bizCode = result.body?.bizCode
  if (/^-?\d+$/.test(String(bizCode))) body.bizCode = Number(bizCode)
  return {
    status: code === 301 ? 200 : result.status,
    body,
    cookie: code === 200 ? result.cookie : [],
  }
}
