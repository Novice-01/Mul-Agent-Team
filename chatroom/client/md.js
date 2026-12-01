/* 一个够用的 markdown 渲染器。
 *
 * 为什么不引 marked / markdown-it：
 *   1. 服务端常常跑在没有外网的机器上，CDN 加载失败 = 页面白屏；
 *   2. 打进去要额外几百 KB，而这里只需要「看得懂代码块、表格、链接」；
 *   3. 安全边界自己拿着最放心——见下面第一条原则。
 *
 * 安全原则（别改）：
 *   **先把整段文本转义，再往里拼我们自己生成的标签。**
 *   原始 HTML 一律当文字显示，不解析。这样 agent 输出里的 <img onerror>
 *   <script> 都只是几个字符，不可能变成节点。渲染完的 HTML 塞进
 *   innerHTML 才是安全的，因为里面每一个尖括号都是我们写进去的。
 */
(function (global) {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function safeUrl(u) {
    var s = String(u || '').trim();
    if (!s) return '';
    if (s.charAt(0) === '#') return s;
    var low = s.toLowerCase();
    if (low.indexOf('javascript:') === 0 || low.indexOf('data:') === 0 ||
        low.indexOf('vbscript:') === 0) return '';
    if (/^https?:\/\//i.test(s) || /^mailto:/i.test(s)) return s;
    if (/^[a-z][a-z0-9+.-]*:/i.test(s)) return '';   // 其它协议一律不放行
    return s;                                        // 相对路径
  }

  // 行内：输入是**未转义**的原文
  function inline(raw) {
    var t = esc(raw);
    var codes = [];

    t = t.replace(/`([^`\n]+)`/g, function (_, p1) {
      codes.push(p1);
      return '\u0000' + (codes.length - 1) + '\u0000';
    });
    // 图片：不加载远程资源（会被用来探测「这台机器在线」），退化成 alt 文字
    t = t.replace(/!\[([^\]]*)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/g,
      function (_, alt) { return alt ? '［' + alt + '］' : ''; });
    // 链接：URL 里允许一层括号（维基那种 xxx_(disambiguation)），
    // 否则第一个 ) 就被当结尾，剩下半个括号漏在正文里
    t = t.replace(/\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/g,
      function (_, text, url) {
        var u = safeUrl(url);
        if (!u) return text;
        return '<a href="' + u + '" target="_blank" rel="noopener noreferrer">' + text + '</a>';
      });
    t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    t = t.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    t = t.replace(/~~([^~]+)~~/g, '<del>$1</del>');
    t = t.replace(/\u0000(\d+)\u0000/g, function (_, i) {
      return '<code>' + codes[+i] + '</code>';
    });
    return t;
  }

  function splitRow(line) {
    var s = line.trim();
    if (s.charAt(0) === '|') s = s.slice(1);
    if (s.charAt(s.length - 1) === '|') s = s.slice(0, -1);
    return s.split('|').map(function (c) { return c.trim(); });
  }

  function codeBlock(lang, body) {
    var l = esc(lang || '');
    return '<div class="code">' +
      '<div class="code-h"><span class="code-lang">' + (l || 'code') + '</span>' +
      '<button type="button" class="code-copy">复制</button></div>' +
      '<pre><code>' + esc(body) + '</code></pre></div>';
  }

  function render(src) {
    var lines = String(src == null ? '' : src).replace(/\r\n?/g, '\n').split('\n');
    var out = [];
    var i = 0;

    while (i < lines.length) {
      var line = lines[i];

      // 围栏代码块
      var fence = line.match(/^\s*(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/);
      if (fence) {
        var mark = fence[1];
        var lang = fence[2] || '';
        var body = [];
        i++;
        while (i < lines.length) {
          var close = lines[i].match(/^\s*(`{3,}|~{3,})\s*$/);
          if (close && close[1].charAt(0) === mark.charAt(0) &&
              close[1].length >= mark.length) { i++; break; }
          body.push(lines[i]);
          i++;
        }
        out.push(codeBlock(lang, body.join('\n')));
        continue;
      }

      // 空行
      if (!line.trim()) { i++; continue; }

      // 标题
      var h = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
      if (h) {
        var lv = h[1].length;
        out.push('<h' + lv + '>' + inline(h[2]) + '</h' + lv + '>');
        i++;
        continue;
      }

      // 分隔线
      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
        out.push('<hr>');
        i++;
        continue;
      }

      // 引用：整段收集后递归渲染
      if (/^\s{0,3}>/.test(line)) {
        var quoted = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) {
          quoted.push(lines[i].replace(/^\s{0,3}>\s?/, ''));
          i++;
        }
        out.push('<blockquote>' + render(quoted.join('\n')) + '</blockquote>');
        continue;
      }

      // 表格：本行有竖线且下一行是分隔行
      if (line.indexOf('|') >= 0 && i + 1 < lines.length &&
          /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1]) &&
          lines[i + 1].indexOf('-') >= 0) {
        var head = splitRow(line);
        i += 2;
        var rows = [];
        while (i < lines.length && lines[i].indexOf('|') >= 0 && lines[i].trim()) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        var tb = '<div class="tbl"><table><thead><tr>';
        for (var c = 0; c < head.length; c++) tb += '<th>' + inline(head[c]) + '</th>';
        tb += '</tr></thead><tbody>';
        for (var r = 0; r < rows.length; r++) {
          tb += '<tr>';
          for (var c2 = 0; c2 < rows[r].length; c2++) {
            tb += '<td>' + inline(rows[r][c2]) + '</td>';
          }
          tb += '</tr>';
        }
        out.push(tb + '</tbody></table></div>');
        continue;
      }

      // 列表：收集连续项，按缩进叠嵌套
      if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
        var items = [];
        while (i < lines.length) {
          var m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
          if (!m) {
            // 缩进的续行并到上一项，否则一段多行的列表项会被拆成碎片
            if (items.length && /^\s{2,}\S/.test(lines[i])) {
              items[items.length - 1].text += ' ' + lines[i].trim();
              i++;
              continue;
            }
            break;
          }
          items.push({
            indent: m[1].replace(/\t/g, '  ').length,
            ordered: /\d/.test(m[2]),
            text: m[3]
          });
          i++;
        }
        out.push(renderList(items));
        continue;
      }

      // 段落：吃到空行或下一个块起点
      var para = [line];
      i++;
      while (i < lines.length && lines[i].trim() &&
             !/^\s*(`{3,}|~{3,})/.test(lines[i]) &&
             !/^\s{0,3}#{1,6}\s/.test(lines[i]) &&
             !/^\s{0,3}>/.test(lines[i]) &&
             !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
        para.push(lines[i]);
        i++;
      }
      out.push('<p>' + para.map(inline).join('<br>') + '</p>');
    }

    return out.join('\n');
  }

  function renderList(items) {
    var html = '';
    var stack = [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var depth = Math.floor(it.indent / 2);
      var tag = it.ordered ? 'ol' : 'ul';
      while (stack.length && stack[stack.length - 1].depth > depth) {
        html += '</li></' + stack.pop().tag + '>';
      }
      var top = stack.length ? stack[stack.length - 1] : null;
      if (!top || top.depth < depth) {
        html += '<' + tag + '>';
        stack.push({ depth: depth, tag: tag });
      } else if (top.tag !== tag) {
        html += '</li></' + stack.pop().tag + '>';
        html += '<' + tag + '>';
        stack.push({ depth: depth, tag: tag });
      } else {
        html += '</li>';
      }
      html += '<li>' + inline(it.text);
    }
    while (stack.length) html += '</li></' + stack.pop().tag + '>';
    return html;
  }

  global.MD = { render: render, inline: inline, esc: esc };
})(window);
