(function () {
    var bar = document.querySelector('.hr-sidebar');
    if (!bar || bar.querySelector('.hr-pin-btn')) return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'hr-pin-btn';
    function apply(pinned) {
        document.body.classList.toggle('sidebar-pinned', pinned);
        btn.setAttribute('aria-pressed', pinned);
        btn.innerHTML = pinned
            ? '<i class="bi bi-pin-angle-fill"></i> Unpin sidebar'
            : '<i class="bi bi-pin-angle"></i> Keep sidebar open';
    }
    var saved = false;
    try { saved = localStorage.getItem('sidebarPinned') === '1'; } catch (e) {}
    apply(saved);
    btn.addEventListener('click', function () {
        var pinned = !document.body.classList.contains('sidebar-pinned');
        apply(pinned);
        try { localStorage.setItem('sidebarPinned', pinned ? '1' : '0'); } catch (e) {}
        btn.blur();
    });
    var top = bar.querySelector('.hr-sidebar-brand-group');
    if (top) { top.appendChild(btn); } else { bar.prepend(btn); }
})();
