// Turns design-note.html into the PDF:  node docs/render.js   (needs Playwright)
const {chromium} = require('playwright');
(async () => {
  const b = await chromium.launch(), p = await b.newPage();
  await p.goto('file://' + __dirname + '/design-note.html');
  await p.pdf({path: __dirname + '/design-note.pdf', preferCSSPageSize: true, printBackground: true});
  await b.close();
})();
