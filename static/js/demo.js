(function () {
  var people = [
    ['Demo Admin', 'HR', 60000, 'Absent'], ['Aarav Mehta', 'Operations', 42000, 'Present'],
    ['Diya Nair', 'Finance', 55000, 'Present'], ['Kabir Singh', 'Sales', 38000, 'Absent'],
    ['Meera Iyer', 'HR', 47000, 'Present'], ['Rohan Das', 'Operations', 36000, 'Present'],
    ['Sara Khan', 'Engineering', 72000, 'Leave'], ['Vikram Rao', 'Engineering', 68000, 'Present']
  ].map(function (p) { return {name: p[0], dept: p[1], pay: p[2], status: p[3], used: p[3] === 'Leave' ? 1 : 0, in: p[3] === 'Present' ? '09:05' : '', out: ''}; });
  var leaves = [{who: 3, type: 'Sick Leave', days: 1, status: 'Pending'}, {who: 5, type: 'Casual Leave', days: 2, status: 'Pending'}];
  var exceptions = [{who: 2, text: 'Missed check-out', status: 'Pending'}];
  var documents = [{who: 7, text: 'PAN card', status: 'Pending'}, {who: 4, text: 'Address proof', status: 'Pending'}];
  var exits = [{who: 1, text: 'Resignation, 30 days notice', status: 'Pending'}];
  var projects = [['Website revamp', 4, 7, 1], ['Payroll rollout', 3, 4, 0], ['Client onboarding', 2, 5, 2]];
  var page = 'dashboard', paid = false, slip = null;
  var view = document.getElementById('view');
  var now = new Date();

  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
  function inr(n) { return '₹' + n.toLocaleString('en-IN'); }
  function day(d, o) { return d.toLocaleDateString('en-IN', o); }
  function time() { return new Date().toTimeString().slice(0, 5); }
  function count(s) { return people.filter(function (p) { return p.status === s; }).length; }
  function open(list) { return list.filter(function (x) { return x.status === 'Pending'; }).length; }
  function pending() { return open(leaves) + open(exceptions) + open(documents) + open(exits); }
  function badge(s) { var c = {Present: 'present', Approved: 'present', Verified: 'present', Paid: 'present', Absent: 'absent', Rejected: 'absent'}[s] || 'leave'; return '<span class="attendance-status ' + c + '">' + s + '</span>'; }
  function person(p) { return '<div class="table-person"><span class="table-avatar">' + esc(p.name.charAt(0).toUpperCase()) + '</span><strong>' + esc(p.name) + '</strong></div>'; }
  function btn(act, i, label, light) { return '<button type="button" class="btn btn-sm ' + (light ? 'btn-outline-secondary' : 'btn-primary') + '" data-act="' + act + '" data-i="' + i + '">' + label + '</button>'; }
  function table(head, rows) {
    return '<div class="table-responsive"><table class="hr-dashboard-table"><thead><tr>' + head.map(function (h) { return '<th>' + h + '</th>'; }).join('') + '</tr></thead><tbody>' +
      (rows.length ? rows.map(function (r) { return '<tr><td>' + r.join('</td><td>') + '</td></tr>'; }).join('') : '<tr><td class="hr-empty-table" colspan="' + head.length + '">Nothing here.</td></tr>') + '</tbody></table></div>';
  }
  function card(label, title, body, extra) {
    return '<article class="hr-card hr-wide-card"><div class="hr-card-header"><div><span class="hr-section-label">' + label + '</span><h2>' + title + '</h2></div>' + (extra || '') + '</div>' + body + '</article>';
  }
  function welcome(kicker, title, text) {
    return '<section class="hr-welcome"><div><span class="hr-kicker">' + kicker + '</span><h1>' + title + '</h1><p>' + text + '</p></div><div class="hr-header-side"><span class="hr-live-pill"><span></span> Demo</span><div class="hr-date">' + day(now, {weekday: 'short', day: 'numeric', month: 'short', year: 'numeric'}) + '</div></div></section>';
  }
  function go(to, text) { return '<a href="#" class="hr-text-link" data-page="' + to + '">' + text + ' →</a>'; }
  function metric(label, value, note, cls) { return '<div class="hr-metric-card ' + (cls || '') + '"><div class="hr-metric-top"><span class="hr-metric-label">' + label + '</span></div><strong class="hr-metric-value">' + value + '</strong><span class="hr-metric-note">' + note + '</span></div>'; }
  function holidays() {
    var list = [[1, 14, 'Makar Sankranti', 1], [1, 26, 'Republic Day'], [5, 1, 'Labour Day'], [8, 15, 'Independence Day'], [10, 2, 'Gandhi Jayanti'], [12, 25, 'Christmas']];
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return list.map(function (h) {
      var d = new Date(now.getFullYear(), h[0] - 1, h[1]);
      if (d < today) d.setFullYear(d.getFullYear() + 1);
      return {date: d, name: h[2], optional: h[3]};
    }).sort(function (a, b) { return a.date - b.date; });
  }
  function holidayType(h) { return h.optional ? '<span class="holiday-type optional">Optional</span>' : '<span class="holiday-type mandatory">Company</span>'; }
  function projectTable() { return table(['Project', 'People', 'Open actions', 'Overdue'], projects); }
  function attendanceTable() {
    return table(['Date', 'Employee', 'Status', 'Check In', 'Check Out'], people.map(function (p) {
      return [day(now, {day: '2-digit', month: 'short', year: 'numeric'}), person(p), badge(p.status), p.in || '—', p.out || '—'];
    }));
  }
  function review(list, head, yes) {
    var name = list === leaves ? 'leaves' : list === exceptions ? 'exceptions' : list === documents ? 'documents' : 'exits';
    return table(['Employee', head, 'Status', ''], list.map(function (x, i) {
      var what = x.type ? x.type + ', ' + x.days + ' day(s)' : x.text;
      return [person(people[x.who]), what, badge(x.status), x.status === 'Pending' ? btn(name + ':' + yes, i, 'Approve') + ' ' + btn(name + ':Rejected', i, 'Reject', true) : ''];
    }));
  }

  var pages = {
    dashboard: function () {
      var rows = [['L', 'Leave Requests', 'Awaiting approval', 'leaves', open(leaves)], ['A', 'Attendance Exceptions', 'Correction requests', 'exceptions', open(exceptions)],
        ['D', 'Document Review', 'Awaiting verification', 'documents', open(documents)], ['X', 'Resignations', 'Awaiting HR action', 'exits', open(exits)]];
      var onLeave = count('Leave');
      return welcome('NumaHr / HR CONTROL CENTER', 'Good day, <strong>Demo Admin</strong>', 'Here’s what is happening across your workforce and what needs attention today.') +
        '<section class="hr-metric-grid">' + metric('Total Employees', people.length, people.length + ' active employees') +
        metric('Present Today', count('Present'), Math.round(count('Present') / people.length * 100) + '% attendance', 'metric-green') +
        metric('Absent Today', count('Absent'), 'Attendance marked absent', 'metric-coral') +
        metric('On Leave', onLeave, 'Approved leave today') +
        metric('Pending Actions', pending(), 'Items waiting for review', 'metric-pending' + (pending() ? ' has-items' : '')) + '</section>' +
        '<section class="hr-main-grid"><div class="hr-row-split"><div class="hr-attendance-col">' +
        card('PROJECTS', 'Projects overview', projectTable(), go('projects', 'All projects')) +
        card('CALENDAR', 'Upcoming holidays', '<div class="hr-holiday-list">' + holidays().slice(0, 3).map(function (h) {
          return '<div class="hr-holiday-row"><div class="holiday-date-box"><strong>' + h.date.getDate() + '</strong><span>' + day(h.date, {month: 'short'}) + '</span></div><div><strong>' + h.name + '</strong><span>' + day(h.date, {weekday: 'long'}) + '</span></div>' + holidayType(h) + '</div>';
        }).join('') + '</div>', go('holidays', 'Calendar')) +
        '</div><article class="hr-card hr-actions-panel"><div class="hr-card-header"><div><span class="hr-section-label">ACTION REQUIRED</span><h2>Pending HR work</h2></div><span class="hr-action-total">' + pending() + '</span></div><div class="hr-action-list">' +
        rows.map(function (r) { return '<a href="#" data-page="' + r[3] + '" class="hr-action-row"><span class="action-row-icon">' + r[0] + '</span><div><strong>' + r[1] + '</strong><span>' + r[2] + '</span></div><b>' + r[4] + '</b></a>'; }).join('') +
        '</div></article></div>' +
        card('ATTENDANCE HISTORY', 'Attendance records', attendanceTable(), '<span class="hr-record-count">' + people.length + ' records</span>') +
        card('LEAVE', 'Leave overview', '<div class="hr-leave-highlight"><strong>' + onLeave + '</strong><span>employees on approved leave today</span></div>', go('leaves', 'View requests')) + '</section>';
    },
    projects: function () { return welcome('PROJECTS', 'Projects', 'Who is working on what.') + card('PROJECTS', 'All projects', projectTable()); },
    punch: function () {
      var me = people[0];
      var title = me.out ? 'Day completed' : me.in ? 'You’re checked in' : 'Ready to start?';
      var text = me.out ? 'Checked in at ' + me.in + ', checked out at ' + me.out + '.' : me.in ? 'Started at ' + me.in + '.' : 'Check in when you begin your workday.';
      var button = me.out ? '' : '<button type="button" class="employee-punch-button" data-act="punch">' + (me.in ? 'Check Out →' : 'Check In →') + '</button>';
      return welcome('MY SPACE', 'My Attendance', 'Punch in and out. The dashboard updates with you.') +
        '<article class="employee-punch-card"><span class="hr-section-label light">TODAY’S ATTENDANCE</span><h2>' + title + '</h2><p>' + text + '</p>' + button + '</article>';
    },
    apply: function () {
      return welcome('MY SPACE', 'Apply Leave', 'Your request shows up under Pending Leave Requests.') +
        card('LEAVE', 'New request', '<div class="demo-form"><select id="ltype" class="form-select"><option>Casual Leave</option><option>Sick Leave</option></select><select id="ldays" class="form-select"><option value="1">1 day</option><option value="2">2 days</option><option value="3">3 days</option></select>' + btn('apply', 0, 'Submit request') + '</div>');
    },
    employees: function () {
      return welcome('PEOPLE', 'Employees', 'Everyone in your organisation.') + card('DIRECTORY', 'View employees', table(['Employee', 'Department', 'Monthly pay', 'Today'], people.map(function (p) {
        return [person(p), p.dept, inr(p.pay), badge(p.status)];
      })), go('add', 'Add employee'));
    },
    add: function () {
      return welcome('PEOPLE', 'Add Employee', 'Add someone and watch the dashboard count change.') +
        card('NEW', 'Employee details', '<div class="demo-form"><input id="ename" class="form-control" maxlength="40" placeholder="Full name"><select id="edept" class="form-select"><option>Operations</option><option>Finance</option><option>Sales</option><option>HR</option><option>Engineering</option></select>' + btn('add', 0, 'Add employee') + '</div>');
    },
    payroll: function () {
      var html = welcome('PEOPLE & PAYROLL', 'Payroll', 'Sample figures for ' + day(now, {month: 'long', year: 'numeric'}) + '.') +
        card('PAYROLL', 'This month', table(['Employee', 'Gross', 'Deductions', 'Net pay', ''], people.map(function (p, i) {
          var cut = Math.round(p.pay * 0.06);
          return [person(p), inr(p.pay), inr(cut), inr(p.pay - cut), paid ? btn('slip', i, 'Payslip', true) : ''];
        })), paid ? badge('Paid') : btn('run', 0, 'Run payroll'));
      if (slip !== null) {
        var p = people[slip], cut = Math.round(p.pay * 0.06);
        html += card('SAMPLE PAYSLIP', esc(p.name), table(['Gross', 'Deductions', 'Net pay'], [[inr(p.pay), inr(cut), '<strong>' + inr(p.pay - cut) + '</strong>']]));
      }
      return html;
    },
    leaves: function () { return welcome('LEAVE', 'Pending Leave Requests', 'Approve or reject.') + card('LEAVE', 'Requests', review(leaves, 'Leave', 'Approved')); },
    exceptions: function () { return welcome('ATTENDANCE', 'Attendance Exceptions', 'Correction requests from your team.') + card('ATTENDANCE', 'Requests', review(exceptions, 'Issue', 'Approved')); },
    documents: function () { return welcome('DOCUMENTS', 'Document Review', 'Verify what employees upload.') + card('DOCUMENTS', 'Uploads', review(documents, 'Document', 'Verified')); },
    exits: function () { return welcome('EXIT', 'Pending Resignations', 'Review exit requests.') + card('EXIT', 'Requests', review(exits, 'Request', 'Approved')); },
    balances: function () {
      return welcome('LEAVE', 'Leave Balances', 'Updates when leave is approved.') + card('BALANCES', 'This year', table(['Employee', 'Allowed', 'Used', 'Left'], people.map(function (p) { return [person(p), 12, p.used, 12 - p.used]; })));
    },
    holidays: function () {
      return welcome('CALENDAR', 'Holiday List', 'Company and optional holidays.') + card('CALENDAR', 'Upcoming', table(['Date', 'Holiday', 'Type'], holidays().map(function (h) { return [day(h.date, {day: '2-digit', month: 'short', year: 'numeric'}), h.name, holidayType(h)]; })));
    },
    schedules: function () {
      return welcome('SCHEDULES', 'Work Schedules', 'Shifts and weekly offs.') + card('SHIFTS', 'Schedules', table(['Schedule', 'Hours', 'Weekly off'], [['General', '09:00 to 18:00', 'Sunday'], ['Early', '07:00 to 16:00', 'Sunday']]));
    }
  };

  function render() {
    view.innerHTML = pages[page]();
    document.querySelectorAll('.hr-sidebar-link').forEach(function (a) { a.classList.toggle('active', a.dataset.page === page); });
  }

  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-page], [data-act]');
    if (!el) return;
    e.preventDefault();
    var act = el.dataset.act, i = Number(el.dataset.i);
    if (el.dataset.page) {
      page = el.dataset.page; slip = null;
      render(); window.scrollTo(0, 0);
      if (window.innerWidth < 992) document.getElementById('sidebarOverlay').click();
      return;
    }
    if (act === 'punch') {
      var me = people[0];
      if (!me.in) { me.in = time(); me.status = 'Present'; } else me.out = time();
    } else if (act === 'apply') {
      leaves.push({who: 0, type: document.getElementById('ltype').value, days: Number(document.getElementById('ldays').value), status: 'Pending'});
      page = 'leaves';
    } else if (act === 'add') {
      var name = document.getElementById('ename').value.trim();
      if (!name) return;
      people.push({name: name, dept: document.getElementById('edept').value, pay: 35000, status: 'Absent', used: 0, in: '', out: ''});
      page = 'employees';
    } else if (act === 'run') {
      paid = true;
    } else if (act === 'slip') {
      slip = i;
    } else {
      var parts = act.split(':');
      var item = {leaves: leaves, exceptions: exceptions, documents: documents, exits: exits}[parts[0]][i];
      item.status = parts[1];
      if (parts[0] === 'leaves' && parts[1] === 'Approved') {
        var p = people[item.who];
        p.status = 'Leave'; p.used += item.days; p.in = ''; p.out = '';
      }
    }
    render();
  });

  render();
})();
