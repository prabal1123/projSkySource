(function () {
  var view = document.getElementById('view');
  var now = new Date();
  function svg(d) { return '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>'; }
  var user = '<circle cx="9" cy="7" r="4"/><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/>';
  var cal = '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>';
  var icons = {
    'Total Employees': ['ic-blue', user], 'Present Today': ['ic-green', user + '<path d="M16 11l2 2 4-4"/>'],
    'Absent Today': ['ic-red', user + '<path d="M17 8l5 5M22 8l-5 5"/>'], 'On Leave': ['ic-violet', cal],
    'Pending Actions': ['ic-amber', '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/>']
  };
  var qa = [
    ['🌴', 'What is my leave balance?', 'Casual Leave: 7 days left\nSick Leave: 5 days left', /balance|bach|kitn/],
    ['📝', 'What is the status of my leave?', 'Casual Leave, 2 day(s): Approved', /status|approv|pending/],
    ['🎉', 'When is the next holiday?', '', /holiday/],
    ['🔍', 'Do I have a missing punch?', 'No day with only one punch this month.', /miss/],
    ['⏰', 'What are my punch times today?', 'First punch: 09:05. No punch out yet.', /punch|check.?(in|out)/],
    ['📊', 'How is my attendance this month?', 'Days with a punch this month: 12\nMarked Present: 11\nMarked Late: 1', /attendance|present|absent|late/],
    ['🕘', 'What is my shift and weekly off?', 'General, 09:00 to 18:00. Weekly off: Sunday.', /shift|weekly off/],
    ['👤', 'Who is my manager?', 'Meera Iyer', /manager/],
    ['📁', 'Are my documents verified?', 'PAN card: Verified\nAddress proof: Pending', /document/],
    ['💰', 'Where is my payslip?', 'Your latest payslip is under Payroll.', /payslip/],
    ['✂️', 'Why was my salary deducted?', 'Sample deductions: PF and professional tax.', /deduct|salary|kati|kyu/]
  ];
  var holiday = 'No upcoming holiday.';
  function later(n) { var d = new Date(now); d.setDate(d.getDate() + n); return d.toLocaleDateString('en-IN', {day: 'numeric', month: 'short', year: 'numeric'}); }
  function block(html) { var t = document.createElement('div'); t.innerHTML = html; return t.firstChild; }
  function answer(i) { return qa[i][2] || holiday; }
  function chips() { return qa.map(function (q, i) { return '<button type="button" data-q="' + i + '"><i>' + q[0] + '</i> ' + q[1] + '</button>'; }).join(''); }
  function enhance() {
    var grid = view.querySelector('.hr-metric-grid');
    var main = view.querySelector('.hr-main-grid');
    if (!grid || !main || view.querySelector('#askHr')) return;
    var row = view.querySelector('.hr-holiday-row');
    if (row) holiday = row.querySelector('div:nth-child(2) strong').textContent + ' on ' + row.querySelector('.holiday-date-box strong').textContent + ' ' + row.querySelector('.holiday-date-box span').textContent;
    var h1 = view.querySelector('.hr-welcome h1');
    var word = now.getHours() < 12 ? 'Good morning' : (now.getHours() < 17 ? 'Good afternoon' : 'Good evening');
    if (h1) h1.innerHTML = h1.innerHTML.replace('Good day', word);
    grid.querySelectorAll('.hr-metric-card').forEach(function (card) {
      var label = card.querySelector('.hr-metric-label');
      var i = label && icons[label.textContent];
      if (i && !card.querySelector('.hr-metric-icon')) label.insertAdjacentHTML('afterend', '<span class="hr-metric-icon ' + i[0] + '">' + svg(i[1]) + '</span>');
    });
    grid.before(block('<article class="askp" id="askHr"><header><span class="askp-logo">✨</span><div><h2>Ask HR</h2><p>Tap a question for a sample answer</p></div><a href="#" data-chat>Open chat <b>&rarr;</b></a></header><div class="askp-chips">' + chips() + '</div><p class="ask-hr-answer" aria-live="polite" hidden></p></article>'));
    var total = Number(grid.querySelector('.hr-metric-value').textContent);
    main.before(block('<section class="hr-card hr-payroll-card"><div class="hr-card-header"><div><span class="hr-section-label">PAYROLL</span><h2>' + now.toLocaleDateString('en-IN', {month: 'long', year: 'numeric'}) + ' payroll</h2></div><a href="#" data-page="payroll" class="hr-text-link">Open payroll &rarr;</a></div><div class="hr-payroll-body"><div class="hr-payroll-bars"><div class="hr-payroll-row"><div class="hr-payroll-row-top"><span>Salaries calculated</span><strong>8 of ' + total + '</strong></div><div class="hr-payroll-track"><div class="hr-payroll-fill" style="width:' + Math.round(800 / total) + '%"></div></div></div></div><div class="hr-payroll-total"><span>Net payout in saved drafts</span><strong>₹3,92,920</strong><small>Sample figures</small></div></div></section>'));
  }
  function openChat() {
    view.innerHTML = '<p><a href="#" data-page="dashboard" class="hr-text-link">&larr; Back to dashboard</a></p><section class="ask"><header class="ask-head"><div class="ask-logo">HR</div><div><h2>Ask HR</h2><p>Sample answers only</p></div></header><div id="chatLog" aria-live="polite"><div class="msg">Hi 👋 Tap a question below, or type or paste your message.</div></div><div class="ask-chips">' + chips() + '</div><form id="chatForm"><textarea id="chatInput" rows="1" maxlength="4000" placeholder="Type or paste here" aria-label="Your message" required></textarea><button type="submit" class="ask-send" aria-label="Send">&#10148;</button></form></section>';
    window.scrollTo(0, 0);
  }
  function say(text, mine) {
    var log = view.querySelector('#chatLog');
    var div = document.createElement('div');
    div.className = mine ? 'msg me' : 'msg';
    div.textContent = text;
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }
  function reply(text) {
    var t = text.toLowerCase();
    var found = [];
    qa.forEach(function (q, i) { if (q[3].test(t)) found.push(answer(i)); });
    say(text, true);
    say(found.join('\n\n') || 'I can answer about leave, holidays, punches, attendance and payslips.');
  }
  view.addEventListener('click', function (e) {
    if (e.target.closest('[data-chat]')) { e.preventDefault(); openChat(); return; }
    var b = e.target.closest('[data-q]');
    if (!b) return;
    if (view.querySelector('#chatLog')) { say(qa[b.dataset.q][1], true); say(answer(b.dataset.q)); return; }
    var out = view.querySelector('.ask-hr-answer');
    view.querySelectorAll('[data-q]').forEach(function (x) { x.classList.toggle('on', x === b); });
    out.textContent = answer(b.dataset.q);
    out.hidden = false;
  });
  view.addEventListener('submit', function (e) {
    e.preventDefault();
    if (e.target.id !== 'chatForm') return;
    var input = view.querySelector('#chatInput');
    if (!input.value.trim()) return;
    reply(input.value);
    input.value = '';
  });
  view.addEventListener('keydown', function (e) {
    if (e.target.id === 'chatInput' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); e.target.form.requestSubmit(); }
  });
  new MutationObserver(enhance).observe(view, {childList: true});
  enhance();
})();
