// EasyPharma Wholesale - Shared UI utilities

(function () {
    'use strict';

    const CSRF_UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

    document.addEventListener('DOMContentLoaded', initializeUI);

    function initializeUI() {
        // Keep global initialisation here so page scripts can safely load in the head.
        console.info('EasyPharma Wholesale initialized');

        const searchInputs = document.querySelectorAll('input[name="search"]');
        searchInputs.forEach((input) => {
            input.addEventListener('input', debounce(() => {
                // Search auto-submit is intentionally opt-in per page.
            }, 500));
        });
    }

    function formatCurrency(value) {
        const amount = Number(value);
        if (!Number.isFinite(amount)) return '₹0.00';

        return new Intl.NumberFormat('en-IN', {
            style: 'currency',
            currency: 'INR',
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        }).format(amount);
    }

    function formatDate(dateString) {
        if (!dateString) return '—';

        const date = new Date(dateString);
        if (Number.isNaN(date.getTime())) return '—';

        return new Intl.DateTimeFormat('en-IN', {
            year: 'numeric',
            month: 'short',
            day: 'numeric'
        }).format(date);
    }

    async function fetchAPI(url, options = {}) {
        const method = (options.method || 'GET').toUpperCase();
        const headers = new Headers(options.headers || {});
        const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData;

        if (!headers.has('Accept')) headers.set('Accept', 'application/json');
        if (options.body != null && !isFormData && !headers.has('Content-Type')) {
            headers.set('Content-Type', 'application/json');
        }

        if (CSRF_UNSAFE_METHODS.has(method) && !headers.has('X-CSRFToken')) {
            const csrfToken = getCookie('csrftoken');
            if (csrfToken) headers.set('X-CSRFToken', csrfToken);
        }

        const response = await fetch(url, { ...options, method, headers });

        if (!response.ok) {
            let detail = response.statusText || 'Request failed';
            try {
                const errorData = await response.json();
                detail = errorData.detail || errorData.message || detail;
            } catch (_) {
                // Keep the HTTP status text when the response is not JSON.
            }
            throw new Error(`API error (${response.status}): ${detail}`);
        }

        if (response.status === 204) return null;

        const contentType = response.headers.get('content-type') || '';
        if (contentType.includes('application/json')) return response.json();
        return response.text();
    }

    function getCookie(name) {
        if (!document.cookie) return null;

        const prefix = `${name}=`;
        const cookie = document.cookie.split(';').map((item) => item.trim())
            .find((item) => item.startsWith(prefix));

        return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : null;
    }

    function showNotification(message, type = 'success') {
        const allowedTypes = new Set(['success', 'danger', 'warning', 'info', 'primary']);
        const safeType = allowedTypes.has(type) ? type : 'info';
        const icons = {
            success: 'bi-check-circle-fill',
            danger: 'bi-exclamation-triangle-fill',
            warning: 'bi-exclamation-circle-fill',
            info: 'bi-info-circle-fill',
            primary: 'bi-info-circle-fill'
        };

        const notification = document.createElement('div');
        notification.className = `alert alert-${safeType} d-flex align-items-start gap-2 shadow`;
        notification.setAttribute('role', safeType === 'danger' ? 'alert' : 'status');
        notification.setAttribute('aria-live', safeType === 'danger' ? 'assertive' : 'polite');
        notification.style.cssText = [
            'position:fixed',
            'top:20px',
            'right:20px',
            'z-index:9999',
            'min-width:min(300px, calc(100vw - 40px))',
            'max-width:calc(100vw - 40px)',
            'margin:0'
        ].join(';');

        const icon = document.createElement('i');
        icon.className = `bi ${icons[safeType]}`;
        icon.setAttribute('aria-hidden', 'true');

        const text = document.createElement('span');
        text.textContent = String(message ?? '');

        notification.append(icon, text);
        document.body.appendChild(notification);

        window.setTimeout(() => notification.remove(), 3500);
        return notification;
    }

    function confirmDelete(message = 'Are you sure you want to delete this item?') {
        return window.confirm(message);
    }

    function escapeCSVValue(value) {
        let text = value == null ? '' : String(value);

        // Prevent spreadsheet formula execution for values originating from data.
        if (/^[\s]*[=+@-]/.test(text)) text = `'${text}`;

        return `"${text.replace(/"/g, '""')}"`;
    }

    function convertToCSV(data) {
        if (!Array.isArray(data) || data.length === 0) return '';

        const headers = Object.keys(data[0]);
        const rows = [
            headers.map(escapeCSVValue).join(','),
            ...data.map((row) => headers.map((header) => escapeCSVValue(row?.[header])).join(','))
        ];

        return rows.join('\r\n');
    }

    function exportToCSV(filename, data) {
        const csv = convertToCSV(data);
        if (!csv) return;

        const blob = new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8;' });
        const objectUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = filename || 'export.csv';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(objectUrl);
    }

    function printPage(title = document.title) {
        const printWindow = window.open('', '_blank', 'height=700,width=1000');
        if (!printWindow) {
            showNotification('Please allow pop-ups to print this page.', 'warning');
            return;
        }

        const safeTitle = String(title || document.title);
        const stylesheets = [
            'https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css',
            new URL('/static/css/erp-modern.css', window.location.origin).href
        ];

        printWindow.document.open();
        printWindow.document.write('<!doctype html><html><head><meta charset="utf-8"><title></title>');
        stylesheets.forEach((href) => {
            const link = printWindow.document.createElement('link');
            link.rel = 'stylesheet';
            link.href = href;
            printWindow.document.head.appendChild(link);
        });
        printWindow.document.title = safeTitle;
        printWindow.document.close();

        const content = printWindow.document.createElement('main');
        content.innerHTML = document.body.innerHTML;
        printWindow.document.body.appendChild(content);
        printWindow.focus();

        printWindow.addEventListener('load', () => {
            printWindow.print();
            printWindow.close();
        }, { once: true });
    }

    function debounce(func, wait = 300) {
        let timeoutId;
        return function debounced(...args) {
            window.clearTimeout(timeoutId);
            timeoutId = window.setTimeout(() => func.apply(this, args), wait);
        };
    }

    // Preserve the existing global API used by templates and page-specific scripts.
    Object.assign(window, {
        formatCurrency,
        formatDate,
        fetchAPI,
        getCookie,
        showNotification,
        confirmDelete,
        exportToCSV,
        convertToCSV,
        printPage,
        debounce
    });
})();
