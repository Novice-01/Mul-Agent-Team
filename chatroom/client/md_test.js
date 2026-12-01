/* md.js 的自测。跑法：node md_test.js
 *
 * 重点不是「渲染得好不好看」，是**安全边界**：agent 的输出不可信，
 * 它完全可能夹带 <script> 或者 javascript: 链接。这里断言的是
 * 「渲染结果里不允许出现任何不是我们自己写的标签」。
 */
const fs = require('fs');
const path = require('path');

const window = {};
eval(fs.readFileSync(path.join(__dirname, 'md.js'), 'utf8'));
const MD = window.MD;

let n = 0;
function ok(cond, msg, extra) {
  n++;
  if (!cond) {
    console.error('FAIL: ' + msg + (extra ? '\n  ' + extra : ''));
    process.exit(1);
  }
}

// ---- 安全：一条都不能漏
const evil = [
  '<script>alert(1)</script>',
  '<img src=x onerror=alert(1)>',
  '<svg/onload=alert(1)>',
  '<iframe src="javascript:alert(1)"></iframe>',
  '<a href="javascript:alert(1)">x</a>',
];
for (const src of evil) {
  const html = MD.render(src);
  ok(html.indexOf('<script') < 0, '脚本标签活着出去了: ' + src, html);
  ok(html.indexOf('<img') < 0, 'img 标签活着出去了: ' + src, html);
  ok(html.indexOf('<svg') < 0, 'svg 标签活着出去了: ' + src, html);
  ok(html.indexOf('<iframe') < 0, 'iframe 活着出去了: ' + src, html);
  ok(html.indexOf('href="javascript:') < 0, 'javascript 协议漏了: ' + src, html);
}

// markdown 语法形成的链接同样要过白名单
const badLink = MD.render('[点我](javascript:alert(1))');
ok(badLink.indexOf('javascript:') < 0, 'markdown 链接里的 javascript: 没挡住', badLink);
ok(badLink.indexOf('<a ') < 0, '危险链接不该生成 <a>', badLink);

const dataLink = MD.render('[x](data:text/html;base64,PHNjcmlwdD4=)');
ok(dataLink.indexOf('data:') < 0, 'data: 协议没挡住', dataLink);

// ---- 结构：该有的都得有
const code = MD.render('前\n\n```python\ndef f(x):\n    return x\n```\n\n后');
ok(code.indexOf('class="code-lang">python<') >= 0, '代码块语言丢了', code);
ok(code.indexOf('    return x') >= 0, '代码缩进被吃了', code);
ok(code.indexOf('code-copy') >= 0, '没有复制按钮', code);

const tbl = MD.render('| a | b |\n| --- | --- |\n| 1 | 2 |');
ok(tbl.indexOf('<th>a</th>') >= 0 && tbl.indexOf('<td>1</td>') >= 0, '表格没渲染', tbl);

const list = MD.render('- 一\n- 二\n  - 二点一');
ok(list.indexOf('<ul><li>一</li>') >= 0, '列表没渲染', list);
ok(list.indexOf('<ul><li>二点一</li></ul>') >= 0, '嵌套列表没渲染', list);

const inline = MD.render('用 `npm test`，**粗**，*斜*，~~删~~，[链](https://e.com/a_(b))');
ok(inline.indexOf('<code>npm test</code>') >= 0, '行内代码没渲染', inline);
ok(inline.indexOf('<strong>粗</strong>') >= 0, '加粗没渲染', inline);
ok(inline.indexOf('<em>斜</em>') >= 0, '斜体没渲染', inline);
ok(inline.indexOf('<del>删</del>') >= 0, '删除线没渲染', inline);
ok(inline.indexOf('href="https://e.com/a_(b)"') >= 0, '带括号的链接地址被截断了', inline);

// 围栏里出现的反引号不能把代码块提前截断
const tricky = MD.render('```\n含 ``` 三个反引号的正文\n```');
ok(tricky.indexOf('含 ``` 三个反引号的正文') >= 0, '内容里的围栏把代码块截断了', tricky);

console.log('md.js 自测通过（' + n + ' 项）');
