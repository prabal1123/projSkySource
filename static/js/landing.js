(function () {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches || !('IntersectionObserver' in window)) return;

  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
    });
  }, { threshold: 0.15 });

  document.querySelectorAll('.head, .card, .contact > div, .contact form').forEach(function (el) {
    el.style.setProperty('--d', (Array.from(el.parentNode.children).indexOf(el) % 3) * 0.12 + 's');
    el.classList.add('reveal');
    io.observe(el);
  });

  document.querySelectorAll('.stats b').forEach(function (el) {
    var end = parseInt(el.textContent, 10), start = null;
    el.textContent = '0';
    requestAnimationFrame(function step(t) {
      start = start || t;
      var p = Math.min((t - start) / 1200, 1);
      el.textContent = Math.round(end * (1 - Math.pow(1 - p, 3)));
      if (p < 1) requestAnimationFrame(step);
    });
  });
})();
