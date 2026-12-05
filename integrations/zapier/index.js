module.exports = require('./src/app').buildApp(
  require('./package.json').version,
  require('zapier-platform-core').version
);
