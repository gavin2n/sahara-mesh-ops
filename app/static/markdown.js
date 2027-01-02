/* Safe, zero-dependency Markdown -> HTML renderer for offline Field Docs */

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function slugifyHeading(raw) {
  return String(raw ?? '')
    .toLowerCase()
    .replace(/`[^`]*`/g, (m) => m.slice(1, -1))
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48) || 'section';
}

function isTableSeparator(line) {
  return /^\s*\|?[\s:|-]+\|[\s:|-]+\|?\s*$/.test(line || '');
}

function renderInline(raw) {
  let out = escapeHtml(raw);
  // Inline code first via placeholder tokens so * and _ inside code aren't touched
  const codes = [];
  out = out.replace(/`([^`]+)`/g, (_m, code) => {
    const idx = codes.length;
    codes.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  // Links [text](url) — allow internal .md doc jumps and https/http
  out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_m, text, href) => {
    const cleanHref = href.trim();
    if (/^[A-Za-z0-9_.-]+\.md$/i.test(cleanHref)) {
      const slug = cleanHref.replace(/\.md$/i, '');
      return `<a href="#doc:${escapeHtml(slug)}" data-doc-link="${escapeHtml(slug)}">${text}</a>`;
    }
    if (/^https?:\/\//i.test(cleanHref)) {
      return `<a href="${escapeHtml(cleanHref)}" target="_blank" rel="noopener noreferrer">${text}</a>`;
    }
    return `<span class="text-muted">${text}</span>`;
  });
  // Bold+italic, bold, italic, strikethrough
  out = out.replace(/\*\*\*([^*]+)\*\*\*/g, '<strong><em>$1</em></strong>');
  out = out.replace(/\*\*((?:(?!\*\*).)+?\*?)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
  // Restore code tokens
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codes[Number(idx)] || '');
  return out;
}

export function renderMarkdown(mdText) {
  const lines = String(mdText || '').replace(/\r\n/g, '\n').split('\n');
  const html = [];
  let i = 0;
  let headingIdx = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block with Copy button wrapper
    if (line.trim().startsWith('```')) {
      const lang = line.trim().slice(3).trim();
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        buf.push(escapeHtml(lines[i]));
        i++;
      }
      i++; // consume closing fence
      html.push(
        `<div class="md-pre-wrap">` +
        `<button type="button" class="md-copy-btn">Copy</button>` +
        `<pre class="md-pre"${lang ? ` data-lang="${escapeHtml(lang)}"` : ''}><code>${buf.join('\n')}</code></pre>` +
        `</div>`
      );
      continue;
    }

    // Horizontal rule
    if (/^---+\s*$/.test(line.trim())) {
      html.push('<hr class="md-hr" />');
      i++;
      continue;
    }

    // Headings h1-h6 with deterministic IDs for TOC jump links
    const hm = /^(#{1,6})\s+(.+)$/.exec(line);
    if (hm) {
      const lvl = hm[1].length;
      const text = hm[2].trim();
      const hid = `doc-h-${slugifyHeading(text)}-${headingIdx++}`;
      html.push(`<h${lvl} id="${hid}" class="md-h${lvl}">${renderInline(text)}</h${lvl}>`);
      i++;
      continue;
    }

    // Blockquote
    if (line.trim().startsWith('>')) {
      const bq = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        bq.push(renderInline(lines[i].trim().replace(/^>\s?/, '')));
        i++;
      }
      html.push(`<blockquote class="md-quote">${bq.join('<br/>')}</blockquote>`);
      continue;
    }

    // GFM Table
    if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const splitRow = (r) => r.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
      const headers = splitRow(line);
      i += 2;
      let t = '<div class="table-wrap md-table-wrap"><table><thead><tr>';
      for (const h of headers) t += `<th>${renderInline(h)}</th>`;
      t += '</tr></thead><tbody>';
      while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
        const cols = splitRow(lines[i]);
        t += '<tr>';
        for (let c = 0; c < headers.length; c++) {
          t += `<td>${renderInline(cols[c] ?? '')}</td>`;
        }
        t += '</tr>';
        i++;
      }
      t += '</tbody></table></div>';
      html.push(t);
      continue;
    }

    // Unordered list
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*[-*]\s+/, ''))}</li>`);
        i++;
      }
      html.push(`<ul class="md-list">${items.join('')}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const startNum = Number((/^\s*(\d+)\.\s+/.exec(line) || [0, 1])[1]);
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ''))}</li>`);
        i++;
      }
      html.push(`<ol class="md-list"${startNum > 1 ? ` start="${startNum}"` : ''}>${items.join('')}</ol>`);
      continue;
    }

    // Blank line
    if (line.trim() === '') {
      i++;
      continue;
    }

    // Paragraph (join contiguous non-structural lines, stopping before tables)
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trim().startsWith('```') &&
      !lines[i].trim().startsWith('#') &&
      !lines[i].trim().startsWith('>') &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !/^---+\s*$/.test(lines[i].trim()) &&
      !(lines[i].includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      pLines.push(renderInline(lines[i].trim()));
      i++;
    }
    html.push(`<p class="md-p">${pLines.join(' ')}</p>`);
  }

  return html.join('\n');
}
