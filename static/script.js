'use strict';

let lastAnalysis = null;

function apiKeyHeaders() {
    return { 'Content-Type': 'application/json', 'Accept': 'application/json' };
}

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function markdownToHtml(value) {
    const text = String(value ?? '');

    if (!text.trim()) return '<div class="md-empty">No content available.</div>';

    // Escape everything first so LLM output is never inserted as raw HTML.
    let html = escapeHtml(text);

    // Fenced code blocks (```lang ... ```) must be processed before inline code.
    html = html.replace(/```([\w+-]*)\n([\s\S]*?)```/g, function(match, lang, code) {
        const escapedCode = escapeHtml(code.trim());
        const langClass = lang ? ' language-' + lang : '';
        return '<div class="code-block-wrapper"><pre><code class="code-output' + langClass + '">' + escapedCode + '</code></pre></div>';
    });

    // Inline code (`...`) — process after fenced blocks are handled.
    html = html.replace(/`([^`]+)`/g, '<code>$1</code>');

    // Tables: detect pipe-delimited rows
    const lines = html.split('\n');
    const outLines = [];
    let inTable = false;
    let tableRows = [];

    function flushTable() {
        if (tableRows.length === 0) return '';
        let t = '<table><thead><tr>';
        const headerCells = tableRows[0].split('|').map(function(c) { return c.trim(); });
        headerCells.forEach(function(cell) { t += '<th>' + escapeHtml(cell) + '</th>'; });
        t += '</tr></thead><tbody>';
        for (var r = 1; r < tableRows.length; r++) {
            const cells = tableRows[r].split('|').map(function(c) { return c.trim(); });
            t += '<tr>';
            cells.forEach(function(cell) { t += '<td>' + escapeHtml(cell) + '</td>'; });
            t += '</tr>';
        }
        t += '</tbody></table>';
        tableRows = [];
        return t;
    }

    for (var i = 0; i < lines.length; i++) {
        const line = lines[i];
        const isTableRow = /^\s*\|/.test(line) || /\|$/.test(line);
        const isSeparator = /^\s*\|?\s*:?-{3,}:?\s*(\|?\s*:?-{3,}:?\s*)*$/.test(line);

        if (isTableRow && !isSeparator) {
            if (!inTable) { inTable = true; tableRows = []; }
            tableRows.push(line);
        } else {
            if (inTable) {
                outLines.push(flushTable());
                inTable = false;
            }
            outLines.push(line);
        }
    }
    if (inTable) outLines.push(flushTable());
    html = outLines.join('\n');

    // Headings (###, ##, #) — must come before <br> conversion.
    html = html.replace(/^#{1,6}\s(.+)$/gm, function(match, content) {
        const level = match.match(/^#+/)[0].length;
        const hClass = level === 1 ? 'md-h1' : level === 2 ? 'md-h2' : level === 3 ? 'md-h3' : 'md-h4';
        return '<h2 class="' + hClass + '">' + content + '</h2>';
    });

    // Horizontal rule
    html = html.replace(/^---+\s*$/gm, '<hr>');

    // Blockquotes
    html = html.replace(/^>\s(.+)$/gm, '<div class="blockquote">$1</div>');

    // Unordered lists
    html = html.replace(/^[\s]*[-*+]\s(.+)$/gm, '<li class="md-list-item">$1</li>');
    html = html.replace(/(<li class="md-list-item">[\s\S]*<\/li>)(\n<li class="md-list-item">[\s\S]*<\/li>)*/gs, function(block) { return '<ul class="md-ul">' + block + '</ul>'; });

    // Ordered lists
    html = html.replace(/^[\s]*\d+\.\s(.+)$/gm, '<li class="md-list-item">$1</li>');
    html = html.replace(/(<li class="md-list-item">[\s\S]*<\/li>)(\n<li class="md-list-item">[\s\S]*<\/li>)*/gs, function(block) { return '<ol class="md-ol">' + block + '</ol>'; });

    // Bold (***) then (**)
    html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
    html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    // Italic (*)
    html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');

    // Remaining newlines -> <br>
    html = html.replace(/\n/g, '<br>');

    return html;
}

function renderSafeHtml(value) {
    return markdownToHtml(value);
}
    return markdownToHtml(value);
}

function renderRefactorDiff(original, refactored) {
    const originalText = String(original ?? '');
    const refactoredText = String(refactored ?? '');
    if (!refactoredText) return '<div class="diff-empty">No refactored code available.</div>';
    if (originalText === refactoredText) {
        return '<div class="diff-identical">Refactored code is identical to the original.</div>' +
            '<pre class="code-output">' + escapeHtml(originalText) + '</pre>';
    }
    return '<div class="diff-container">' +
        '<div class="diff-panel original"><h4 class="diff-header">Original</h4>' +
        '<pre class="code-output">' + escapeHtml(originalText) + '</pre></div>' +
        '<div class="diff-panel refactored"><h4 class="diff-header">Refactored</h4>' +
        '<pre class="code-output">' + escapeHtml(refactoredText) + '</pre></div></div>';
}

function switchTab(tabName) {
    ['review', 'bugs', 'refactor', 'docs'].forEach(name => {
        const btn = document.getElementById('tab-btn-' + name);
        const pane = document.getElementById('tab-' + name);
        if (btn) btn.classList.toggle('active', name === tabName);
        if (pane) pane.classList.toggle('active', name === tabName);
    });
}

function showLoader(tabName, show) {
    const loader = document.getElementById('loader-' + tabName);
    if (!loader) return;
    loader.classList.toggle('hidden', !show);
    loader.classList.toggle('visible', show);
}

function hideAllLoaders() {
    ['review', 'bugs', 'refactor', 'docs'].forEach(name => showLoader(name, false));
}

function setText(id, value) {
    const element = document.getElementById(id);
    if (element) element.textContent = String(value ?? '');
}

function formatProvider(provider) {
    const labels = {
        gemini: 'Gemini',
        groq: 'Groq',
        deterministic: 'Deterministic fallback',
        unknown: 'Provider status unavailable'
    };
    return labels[provider] || 'Provider status unavailable';
}

function setSafeMarkdown(id, value) {
    const element = document.getElementById(id);
    if (element) element.innerHTML = renderSafeHtml(value);
}

function filenameForLanguage(language) {
    const extensions = {
        python: 'py', java: 'java', cpp: 'cpp', 'c++': 'cpp',
        javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts'
    };
    return 'main.' + (extensions[language] || 'txt');
}

async function analyzeCode() {
    const button = document.getElementById('analyze-btn');
    const content = document.getElementById('content')?.value ?? '';
    const language = document.getElementById('language')?.value ?? 'python';

    if (!content.trim()) {
        setText('review-output', 'Please paste some source code before starting analysis.');
        switchTab('review');
        return;
    }

    if (button) button.disabled = true;
    hideAllLoaders();
    ['review', 'bugs', 'refactor', 'docs'].forEach(name => showLoader(name, true));
    setText('review-output', 'Analysis in progress…');
    setText('bugs-output', 'Checking for bugs and vulnerabilities…');
    setText('refactor-output', 'Preparing refactoring results…');
    setText('docs-output', 'Preparing documentation…');
    ['review', 'bugs', 'refactor', 'docs'].forEach(name => {
        setText(`provider-${name}`, 'Provider: pending');
    });
    switchTab('review');

    try {
        const response = await fetch('/analyze', {
            method: 'POST',
            headers: apiKeyHeaders(),
            body: JSON.stringify({ filename: filenameForLanguage(language), language, content })
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            const detail = result.detail;
            throw new Error(typeof detail === 'string' ? detail :
                (detail?.error?.message || detail?.message || result.message ||
                    `Analysis failed (HTTP ${response.status}).`));
        }

        lastAnalysis = { ...result, filename: filenameForLanguage(language), language, content };
        setSafeMarkdown('review-output', result.review || 'No review was returned.');
        setSafeMarkdown('bugs-output', result.bugs || 'No bug analysis was returned.');
        const refactorElement = document.getElementById('refactor-output');
        if (refactorElement) {
            refactorElement.innerHTML = renderRefactorDiff(content, result.refactored || content);
        }
        setSafeMarkdown('docs-output', result.docs || 'No documentation was returned.');
        const providers = result.agent_providers || {};
        const agentNames = {
            review: 'reviewer',
            bugs: 'bug_hunter',
            refactor: 'refactor',
            docs: 'documentation'
        };
        Object.entries(agentNames).forEach(([view, agent]) => {
            setText(`provider-${view}`, `Provider: ${formatProvider(providers[agent])}`);
        });
        setText('refactor-explanation', result.refactor_explanation || '');
        setText('health-score-pill', `Score: ${result.health_score ?? result.metrics?.health_score ?? '--'}`);
        setText('risk-badge', `Risk: ${result.risk_level ?? result.metrics?.risk_level ?? '--'}`);
    } catch (error) {
        const message = error instanceof Error ? error.message : 'An unexpected error occurred.';
        setText('review-output', `Analysis failed: ${message}`);
        setText('bugs-output', 'Bug analysis unavailable because the request failed.');
        setText('refactor-output', 'Refactoring unavailable because the request failed.');
        setText('docs-output', 'Documentation unavailable because the request failed.');
        ['review', 'bugs', 'refactor', 'docs'].forEach(name => {
            setText(`provider-${name}`, 'Provider: unavailable');
        });
        setText('refactor-explanation', '');
        lastAnalysis = null;
        switchTab('review');
    } finally {
        hideAllLoaders();
        if (button) button.disabled = false;
    }
}

async function downloadReport() {
    if (!lastAnalysis) {
        setText('review-output', 'Run an analysis successfully before exporting a report.');
        switchTab('review');
        return;
    }

    const button = document.getElementById('export-btn');
    if (button) button.disabled = true;
    try {
        const response = await fetch('/export/markdown', {
            method: 'POST',
            headers: apiKeyHeaders(),
            body: JSON.stringify(lastAnalysis)
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            const detail = result.detail;
            throw new Error(typeof detail === 'string' ? detail :
                (detail?.message || `Export failed (HTTP ${response.status}).`));
        }
        const blob = new Blob([String(result.content ?? '')], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = result.filename || 'CodeNexus_Audit_Report.md';
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
    } catch (error) {
        setText('review-output', `Export failed: ${error instanceof Error ? error.message : 'Unexpected error.'}`);
        switchTab('review');
    } finally {
        if (button) button.disabled = false;
    }
}

window.analyzeCode = analyzeCode;
window.downloadReport = downloadReport;
window.switchTab = switchTab;
