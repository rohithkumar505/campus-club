// Campus Club Portal: clubs, membership decisions, and role updates without full reloads

const MEMBERSHIP_LABELS = {
    none: 'Not a member',
    Pending: 'Pending',
    Approved: 'Approved',
    Rejected: 'Rejected',
};

function getApproveRoleForRow(triggerEl) {
    const tr = triggerEl.closest('tr');
    if (!tr) return 'Member';
    const sel = tr.querySelector('.js-approve-role');
    return sel && sel.value ? sel.value : 'Member';
}

async function postMembershipDecision(membershipId, decision, roleForApprove) {
    const body = { decision };
    if (decision === 'approve') body.role = roleForApprove || 'Member';
    const res = await fetch(`/api/memberships/${membershipId}/decision`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify(body),
        credentials: 'same-origin',
    });
    const data = await res.json().catch(() => ({}));
    return { res, data };
}

function setJoinButtonState(btn, card) {
    if (!btn || !card) return;
    if (card.can_request_join) {
        btn.disabled = false;
        btn.textContent = card.my_status === 'Rejected' ? 'Request again' : 'Join';
        return;
    }
    btn.disabled = true;
    if (card.my_status === 'Pending') btn.textContent = 'Request sent';
    else if (card.my_status === 'Approved') btn.textContent = 'Member';
    else btn.textContent = '—';
}

function applyClubCardFromApi(article, card) {
    if (!article || !card) return;
    const countEl = article.querySelector('.js-member-count');
    if (countEl) countEl.textContent = String(card.member_count);
    const pill = article.querySelector('.js-membership-pill');
    if (pill) {
        const key = card.my_status == null ? 'none' : card.my_status;
        const cls = (key || 'none').toLowerCase();
        pill.textContent = MEMBERSHIP_LABELS[key] || key;
        pill.setAttribute('data-status', key === 'none' ? 'none' : String(card.my_status));
        pill.className = 'js-membership-pill membership-pill status-' + cls;
    }
    const btn = article.querySelector('.js-join');
    setJoinButtonState(btn, card);
    article.dataset.canJoin = card.can_request_join ? '1' : '0';
}

function initClubJoin() {
    const grid = document.getElementById('clubGrid');
    if (!grid) return;

    grid.addEventListener('click', async (e) => {
        const btn = e.target.closest('.js-join');
        if (!btn || btn.disabled) return;
        const clubId = btn.dataset.clubId;
        if (!clubId) return;

        const article = grid.querySelector(`.club-card[data-club-id="${clubId}"]`);
        btn.disabled = true;

        try {
            const res = await fetch(`/api/clubs/${clubId}/join`, {
                method: 'POST',
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                btn.disabled = false;
                const msg = data.error || (res.status === 409 ? 'Already requested' : 'Request failed');
                alert(msg);
                return;
            }
            if (data.club) {
                applyClubCardFromApi(article, data.club);
            }
        } catch {
            btn.disabled = false;
            alert('Network error. Try again.');
        }
    });
}

function appendMemberRowInManage(membershipId, nameText, email, role) {
    const tbody = document.getElementById('memberRows');
    if (!tbody) return;
    document.getElementById('membersEmptyRow')?.remove();

    const tr = document.createElement('tr');
    tr.className = 'member-row';
    tr.dataset.membershipId = String(membershipId);

    const tdName = document.createElement('td');
    tdName.textContent = nameText;
    const tdEmail = document.createElement('td');
    tdEmail.textContent = email;

    const tdRole = document.createElement('td');
    const sel = document.createElement('select');
    sel.className = 'form-control form-control-sm js-member-role';
    sel.dataset.membershipId = String(membershipId);
    const rVal = role && ['Member', 'Core', 'Head'].includes(role) ? role : 'Member';
    for (const r of ['Member', 'Core', 'Head']) {
        const opt = document.createElement('option');
        opt.value = r;
        opt.textContent = r;
        if (r === rVal) opt.selected = true;
        sel.appendChild(opt);
    }
    sel.addEventListener('change', onMemberRoleChange);
    tdRole.appendChild(sel);
    tr.appendChild(tdName);
    tr.appendChild(tdEmail);
    tr.appendChild(tdRole);
    tbody.appendChild(tr);
}

function onMemberRoleChange(e) {
    const sel = e.target;
    if (!sel.classList.contains('js-member-role')) return;
    const id = sel.dataset.membershipId;
    const newRole = sel.value;
    (async () => {
        const res = await fetch(`/api/memberships/${id}/role`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
            body: JSON.stringify({ role: newRole }),
            credentials: 'same-origin',
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            alert(data.error || 'Could not update role');
            location.reload();
        }
    })();
}

function initMemberRoleSelects() {
    document.querySelectorAll('.js-member-role').forEach((sel) => {
        sel.addEventListener('change', onMemberRoleChange);
    });
}

function initClubManage() {
    const root = document.querySelector('.page-club-manage');
    if (!root) return;

    const countEl = document.getElementById('approvedCount');
    const pendingEmpty = document.getElementById('pendingEmpty');
    const pendingWrap = document.getElementById('pendingWrap');
    const pendingTableBody = document.getElementById('pendingRows');

    initMemberRoleSelects();

    root.addEventListener('click', async (e) => {
        const ap = e.target.closest('.btn-approve');
        const rj = e.target.closest('.js-reject');
        if (!ap && !rj) return;
        const id = (ap || rj).dataset.id;
        const decision = ap ? 'approve' : 'reject';
        const role = ap ? getApproveRoleForRow(ap) : 'Member';

        const { res, data } = await postMembershipDecision(id, decision, role);
        if (!res.ok) {
            alert(data.error || 'Action failed');
            return;
        }

        const tr = root.querySelector(`tr.pending-item[data-membership-id="${id}"]`);
        const nameText = tr?.querySelector('.js-pending-student')?.textContent?.trim() || 'Member';
        const emailText = tr?.querySelector('.js-pending-email')?.textContent?.trim() || '—';
        if (tr) tr.remove();

        if (pendingTableBody && !pendingTableBody.querySelector('.pending-item')) {
            if (pendingEmpty) pendingEmpty.style.display = '';
            if (pendingWrap) pendingWrap.style.display = 'none';
        }

        if (decision === 'approve' && countEl && typeof data.member_count === 'number') {
            countEl.textContent = String(data.member_count);
            appendMemberRowInManage(id, nameText, emailText, data.role || 'Member');
        }
    });
}

function initMembershipIncoming() {
    const tb = document.getElementById('incomingRows');
    if (!tb) return;

    tb.addEventListener('click', async (e) => {
        const ap = e.target.closest('.btn-approve');
        const rj = e.target.closest('.js-reject');
        if (!ap && !rj) return;
        const id = (ap || rj).dataset.id;
        const decision = ap ? 'approve' : 'reject';
        const role = ap ? getApproveRoleForRow(ap) : 'Member';

        const { res, data } = await postMembershipDecision(id, decision, role);
        if (!res.ok) {
            alert(data.error || 'Action failed');
            return;
        }

        const tr = tb.querySelector(`tr[data-membership-id="${id}"]`);
        if (tr) tr.remove();

        if (!tb.querySelector('.pending-item')) {
            tb.innerHTML =
                '<tr id="incomingEmptyRow"><td colspan="6" class="table-empty">No pending join requests for your clubs.</td></tr>';
        }
    });
}

function regBadgeText(e) {
    if (e.my_status == null) return 'Not registered';
    if (e.my_status === 'Registered' || e.my_status === 'Waitlisted') return e.my_status;
    return 'Cancelled';
}

function setEventRegisterButton(btn, e) {
    if (!btn) return;
    if (e.is_past) {
        btn.disabled = true;
        return;
    }
    if (e.can_register) {
        btn.disabled = false;
        btn.textContent = e.my_status === 'Cancelled' ? 'Register again' : 'Register';
        return;
    }
    btn.disabled = true;
    if (e.my_status === 'Waitlisted') btn.textContent = 'On waitlist';
    else if (e.my_status === 'Registered') btn.textContent = 'Registered';
    else btn.textContent = '—';
}

function applyEventFromApi(article, e) {
    if (!article || !e) return;
    const c = article.querySelector('.js-participant-count');
    if (c) c.textContent = String(e.participant_count);
    const b = article.querySelector('.js-reg-badge');
    if (b) {
        const s = e.my_status || 'none';
        b.setAttribute('data-reg-status', s);
        b.textContent = regBadgeText(e);
        const cls = String(s).toLowerCase();
        b.className = 'js-reg-badge reg-badge reg-badge--' + cls;
    }
    setEventRegisterButton(article.querySelector('.js-event-register'), e);
    const canBtn = article.querySelector('.js-event-cancel');
    if (canBtn) {
        if (e.can_cancel) {
            canBtn.style.display = '';
        } else {
            canBtn.style.display = 'none';
        }
    }
}

function initEventRegistration() {
    const root = document.getElementById('eventGrid');
    if (!root) return;
    root.addEventListener('click', async (ev) => {
        const reg = ev.target.closest('.js-event-register');
        const can = ev.target.closest('.js-event-cancel');
        if (!reg && !can) return;
        const isReg = Boolean(reg);
        const btn = isReg ? reg : can;
        if (isReg && btn.disabled) return;
        const eid = btn.dataset.eventId;
        if (!eid) return;
        const url = isReg ? `/api/events/${eid}/register` : `/api/events/${eid}/cancel`;
        const article = root.querySelector(`.event-card[data-event-id="${eid}"]`);
        if (!article) return;
        const msg = article.querySelector('.js-reg-message');
        if (isReg) btn.disabled = true;
        try {
            const res = await fetch(url, {
                method: 'POST',
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                if (isReg) btn.disabled = false;
                alert(data.error || 'Request failed');
                return;
            }
            if (data.event) {
                applyEventFromApi(article, data.event);
                if (msg) {
                    msg.textContent = isReg
                        ? data.message || 'You are registered.'
                        : data.message || 'Registration cancelled.';
                    msg.style.display = 'block';
                }
            }
        } catch {
            if (isReg) btn.disabled = false;
            alert('Network error.');
        }
    });
}

function initEventAttendanceRoster() {
    const root = document.querySelector('.page-event-attendance');
    if (!root) return;
    const eid = root.dataset.eventId;
    const elTotal = document.getElementById('statTotal');
    const elPresent = document.getElementById('statPresent');
    const elRate = document.getElementById('statRate');
    const feedback = document.getElementById('attFeedback');
    root.addEventListener('click', async (e) => {
        const btn = e.target.closest('.js-att-set');
        if (!btn) return;
        const tr = btn.closest('tr[data-student-id]');
        if (!tr) return;
        const studentId = tr.dataset.studentId;
        const status = btn.dataset.status;
        const res = await fetch('/api/attendance/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
            body: JSON.stringify({ event_id: eid, student_id: studentId, status }),
            credentials: 'same-origin',
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            alert(data.error || 'Could not update');
            return;
        }
        if (elTotal) elTotal.textContent = String(data.stats?.total ?? '');
        if (elPresent) elPresent.textContent = String(data.stats?.present ?? '');
        if (elRate) elRate.textContent = `${String(data.stats?.rate ?? 0)}%`;
        const cell = tr.querySelector('.js-cell-status');
        if (cell) {
            cell.textContent = status;
        }
        if (feedback) {
            feedback.textContent = 'Saved.';
            feedback.style.display = 'block';
        }
    });
}

document.addEventListener('DOMContentLoaded', () => {
    document.body.classList.add('app-loaded');
    initClubJoin();
    initClubManage();
    initMembershipIncoming();
    initEventRegistration();
    initEventAttendanceRoster();

    // =========================================================
    // Mobile sidebar drawer
    // =========================================================
    const sidebar = document.getElementById('sidebar');
    const hamburger = document.getElementById('hamburgerBtn');
    const overlay = document.getElementById('sidebarOverlay');
    const closeBtn = document.getElementById('sidebarClose');

    function openSidebar() {
        if (!sidebar) return;
        sidebar.classList.add('sidebar--open');
        if (overlay) overlay.classList.add('sidebar-overlay--visible');
        if (hamburger) hamburger.setAttribute('aria-expanded', 'true');
        document.body.style.overflow = 'hidden'; // Prevent scroll behind
    }

    function closeSidebar() {
        if (!sidebar) return;
        sidebar.classList.remove('sidebar--open');
        if (overlay) overlay.classList.remove('sidebar-overlay--visible');
        if (hamburger) hamburger.setAttribute('aria-expanded', 'false');
        document.body.style.overflow = '';
    }

    if (hamburger) hamburger.addEventListener('click', openSidebar);
    if (overlay) overlay.addEventListener('click', closeSidebar);
    if (closeBtn) closeBtn.addEventListener('click', closeSidebar);

    // Close sidebar when a nav link is tapped (mobile)
    if (sidebar) {
        sidebar.querySelectorAll('.nav-link').forEach(function (link) {
            link.addEventListener('click', function () {
                if (window.innerWidth <= 768) closeSidebar();
            });
        });
    }

    // Close on Escape key
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') closeSidebar();
    });
});
