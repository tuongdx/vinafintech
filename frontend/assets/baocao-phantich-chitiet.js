/* VinaFintech — Chi tiết báo cáo phân tích (/BaoCaoPhanTich/{slug})
   Dữ liệu: /api/research/reports/{id} — chỉ báo cáo đã được quản trị duyệt nội dung AI. */
(function () {
    'use strict';

    var API = '/api/research';

    function $(id) { return document.getElementById(id); }
    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function fmtDate(value) {
        if (!value) return '—';
        var parts = String(value).slice(0, 10).split('-');
        return parts.length === 3 ? parts[2] + '/' + parts[1] + '/' + parts[0] : esc(value);
    }
    function fmtPrice(n) {
        var v = Number(n);
        return isFinite(v) && v > 0 ? v.toLocaleString('vi-VN', { maximumFractionDigits: 2 }) + ' đ' : '';
    }
    function inFrame() { return !!(window.top && window.top !== window); }

    function navigate(path) {
        const host = (window.top && window.top !== window) ? window.top : null;
        if (host) {
            if (path === '/BaoCaoPhanTich') {
                host.postMessage({ type: 'vinafintech-open-baocao-list' }, '*');
            } else if (path === '/') {
                host.postMessage({ type: 'vinafintech-open-home' }, '*');
            }
            return;
        }
        window.location.href = path;
    }

    function openReport(key) {
        const slug = String(key || '').trim();
        if (!slug) return;
        const host = (window.top && window.top !== window) ? window.top : null;
        if (host) {
            host.postMessage({ type: 'vinafintech-open-baocao', slug: slug }, '*');
            return;
        }
        window.location.href = '/BaoCaoPhanTich/' + encodeURIComponent(slug);
    }

    // Slug SEO trên URL (/BaoCaoPhanTich/{slug}) hoặc ?slug= / ?id= khi nằm trong iframe.
    function reportKey() {
        try {
            var params = new URLSearchParams(window.location.search);
            var key = params.get('slug') || params.get('id');
            if (key && /^[A-Za-z0-9-]+$/.test(key)) return key;
            var match = window.location.pathname.match(/^\/BaoCaoPhanTich\/([A-Za-z0-9-]+)\/?$/);
            if (match) return match[1];
        } catch (e) {}
        return '';
    }

    function section(title, bodyHtml, hint) {
        var hintHtml = hint
            ? '<i class="rc-info-tip fas fa-circle-info" tabindex="0" role="img"'
                + ' aria-label="' + esc(hint) + '" data-tip="' + esc(hint) + '"></i>'
            : '';
        return '<div class="rc-section">' + hintHtml + '<h2>' + esc(title) + '</h2>' + bodyHtml + '</div>';
    }

    function textBlock(value) {
        if (!value) return '';
        return '<p>' + esc(value).replace(/\n{2,}/g, '</p><p>').replace(/\n/g, '<br>') + '</p>';
    }

    function relatedBlock(title, items) {
        if (!items || !items.length) return '';
        return '<h3>' + esc(title) + '</h3><div class="rc-related-grid">' + items.map(function (row) {
            var key = String(row.slug || row.id);
            return '<a class="rc-related-item" href="/BaoCaoPhanTich/' + encodeURIComponent(key) + '" data-slug="' + esc(key) + '">'
                + '<span class="t">' + esc(row.title) + '</span>'
                + '<span class="m">' + esc(row.source_name) + ' · ' + fmtDate(row.published_at)
                + (row.recommendation ? ' · ' + esc(row.recommendation) : '') + '</span></a>';
        }).join('') + '</div>';
    }

    function render(item) {
        // "Thông tin báo cáo": thông tin chung + khuyến nghị và giá mục tiêu của báo cáo gốc.
        var metaCells = '';
        metaCells += '<div class="cell"><div class="k">Công ty chứng khoán</div><div class="v">' + esc(item.source_name) + '</div></div>';
        metaCells += '<div class="cell"><div class="k">Loại báo cáo</div><div class="v">' + esc(item.report_type_label) + '</div></div>';
        if (item.industry) metaCells += '<div class="cell"><div class="k">Ngành</div><div class="v">' + esc(item.industry) + '</div></div>';
        metaCells += '<div class="cell"><div class="k">Khuyến nghị của ' + esc(item.source_name) + '</div><div class="v">'
            + (item.recommendation ? esc(item.recommendation) : '—') + '</div></div>';
        metaCells += '<div class="cell"><div class="k">Giá mục tiêu</div><div class="v">'
            + (fmtPrice(item.target_price) || '—') + '</div></div>';

        var aiHtml = '';
        if (item.ai_approved) {
            aiHtml += '<div class="rc-kv" style="margin-bottom:12px;">'
                + '<div class="cell"><div class="k">Nhận định AI VinaFintech</div><div class="v">'
                + (item.ai_recommendation ? esc(item.ai_recommendation) : '—') + '</div></div>'
                + '<div class="cell"><div class="k">Giá mục tiêu theo AI</div><div class="v">'
                + (fmtPrice(item.ai_target_price) || '—') + '</div></div></div>';
            if (item.ai_summary) aiHtml += '<h3>Tóm tắt báo cáo</h3>' + textBlock(item.ai_summary);
            if (item.ai_thesis) aiHtml += '<h3>Luận điểm đầu tư</h3>' + textBlock(item.ai_thesis);
            if (item.ai_growth_drivers) aiHtml += '<h3>Động lực tăng trưởng</h3>' + textBlock(item.ai_growth_drivers);
            if (item.ai_business_results) aiHtml += '<h3>Kết quả kinh doanh</h3>' + textBlock(item.ai_business_results);
            if (item.ai_forecast) aiHtml += '<h3>Dự phóng tài chính</h3>' + textBlock(item.ai_forecast);
            if (item.ai_valuation) aiHtml += '<h3>Định giá</h3>' + textBlock(item.ai_valuation);
            if (item.ai_risks) aiHtml += '<h3>Rủi ro</h3>' + textBlock(item.ai_risks);
            if (item.ai_conclusion) aiHtml += '<h3>Kết luận của báo cáo</h3>' + textBlock(item.ai_conclusion);
        }

        var original = '';
        original += '<div class="rc-actions">';
        if (item.pdf_url) {
            original += '<a class="rc-btn primary" href="' + esc(item.pdf_url) + '" target="_blank" rel="noopener noreferrer">'
                + '<i class="fas fa-file-pdf"></i> Xem báo cáo PDF</a>';
        }
        if (item.source_url) {
            original += '<a class="rc-btn" href="' + esc(item.source_url) + '" target="_blank" rel="noopener noreferrer">'
                + '<i class="fas fa-arrow-up-right-from-square"></i> Báo cáo gốc trên website ' + esc(item.source_name) + '</a>';
        }
        if (!item.pdf_url) {
            original += '<span class="muted" style="font-size:12.5px;align-self:center;">'
                + 'VinaFintech chưa được cấp quyền phân phối PDF của báo cáo này — bạn có thể mở báo cáo gốc tại website công ty chứng khoán.</span>';
        }
        original += '</div>';

        var related = item.related || {};
        var relatedHtml = ''
            + relatedBlock('Báo cáo cùng mã cổ phiếu', related.same_symbol)
            + relatedBlock('Báo cáo khác từ ' + item.source_name, related.same_source)
            + relatedBlock(item.industry ? 'Báo cáo cùng ngành ' + item.industry : 'Báo cáo cùng ngành', related.same_industry);

        $('rcDetail').innerHTML = ''
            + '<div class="rc-detail-head">'
            + '<h1 class="rc-detail-title">' + esc(item.title) + '</h1>'
            + '<div class="rc-detail-meta"><span><i class="far fa-calendar"></i> ' + fmtDate(item.published_at) + '</span>'
            + (item.analyst ? '<span><i class="fas fa-user-tie"></i> ' + esc(item.analyst) + '</span>' : '')
            + '</div>'
            + '</div>'
            + section('Thông tin báo cáo', '<div class="rc-kv">' + metaCells + '</div>')
            + section(
                'Nội dung phân tích AI',
                aiHtml,
                'Khuyến nghị và giá mục tiêu gốc thuộc công ty chứng khoán phát hành báo cáo. '
                + 'Phần “Nhận định AI VinaFintech” do hệ thống tóm tắt tự động và đã được kiểm duyệt. '
                + 'Đây không phải khuyến nghị đầu tư.'
            )
            + section('Báo cáo gốc', original)
            + (relatedHtml ? section('Báo cáo liên quan', relatedHtml) : '');

        var detail = $('rcDetail');
        detail.addEventListener('click', function (event) {
            var link = event.target.closest('a.rc-related-item');
            if (link) {
                event.preventDefault();
                openReport(link.getAttribute('data-slug'));
            }
        });
    }

    function renderError(err) {
        $('rcDetail').innerHTML = ''
            + '<div class="rc-error">'
            + '<i class="fas fa-triangle-exclamation"></i>'
            + '<h3>Không tìm thấy báo cáo</h3>'
            + '<div>Báo cáo có thể đã được ẩn hoặc không tồn tại (' + esc(err && err.message ? err.message : 'lỗi') + ').</div>'
            + '<button type="button" class="rc-btn primary" style="margin-top:12px;" id="rcBackBtn">'
            + '<i class="fas fa-arrow-left"></i> Về danh sách báo cáo</button>'
            + '</div>';
        var btn = $('rcBackBtn');
        if (btn) btn.addEventListener('click', function () { navigate('/BaoCaoPhanTich'); });
    }

    function load() {
        var key = reportKey();
        if (!key) { renderError({ message: 'thiếu mã báo cáo' }); return; }
        fetch(API + '/reports/' + encodeURIComponent(key), { headers: { Accept: 'application/json' } })
            .then(function (res) {
                if (!res.ok) throw new Error('HTTP ' + res.status);
                return res.json();
            })
            .then(render)
            .catch(renderError);
    }

    document.addEventListener('DOMContentLoaded', function () {
        load();
    });
})();
