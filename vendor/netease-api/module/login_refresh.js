const createOption = require('../util/option.js')

module.exports = async (query, request) => {
  const result = await request(
    '/api/login/token/refresh',
    {},
    createOption(query, 'weapi'),
  ).catch((result) => (result?.status ? result : { status: 502 }))
  const code = result.body?.code || result.status
  return {
    status: code === 301 ? 200 : result.status,
    body: { code },
    cookie: code === 200 ? result.cookie : [],
  }
}
