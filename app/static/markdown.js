/* Safe, zero-dependency Markdown -> HTML renderer for offline Field Docs */

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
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
  // Bold + italic
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
  // Restore code tokens
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codes[Number(idx)] || '');
  return out;
}

export function renderMarkdown(mdText) {
  const lines = String(mdText || '').replace(/\r\n/g, '\n').split('\n');
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trim().startsWith('```')) {
      const lang = line.trim().slice(3).trim();
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        buf.push(escapeHtml(lines[i]));
        i++;
      }
      i++; // consume closing fence
      html.push(`<pre class="md-pre"${lang ? ` data-lang="${escapeHtml(lang)}"` : ''}><code>${buf.join('\n')}</code></pre>`);
      continue;
    }

    // Horizontal rule
    if (/^---+\s*$/.test(line.trim())) {
      html.push('<hr class="md-hr" />');
      i++;
      continue;
    }

    // Headings
    const hm = /^(#{1,4})\s+(.+)$/.exec(line);
    if (hm) {
      const lvl = hm[1].length;
      html.push(`<h${lvl} class="md-h${lvl}">${renderInline(hm[2].trim())}</h${lvl}>`);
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
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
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
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ''))}</li>`);
        i++;
      }
      html.push(`<ol class="md-list">${items.join('')}</ol>`);
      continue;
    }

    // Blank line
    if (line.trim() === '') {
      i++;
      continue;
    }

    // Paragraph (join contiguous non-structural lines)
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trim().startsWith('```') &&
      !lines[i].trim().startsWith('#') &&
      !lines[i].trim().startsWith('>') &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !/^---+\s*$/.test(lines[i].trim())
    ) {
      pLines.push(renderInline(lines[i].trim()));
      i++;
    }
    html.push(`<p class="md-p">${pLines.join(' ')}</p>`);
  }

  return html.join('\n');
}
