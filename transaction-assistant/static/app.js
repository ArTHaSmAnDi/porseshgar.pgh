const $ = (id) => document.getElementById(id);
let currentConversation = null;
let busy = false;

function toast(message) {
  const el = $('toast'); el.textContent = message; el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 2600);
}
async function api(url, options = {}) {
  const res = await fetch(url, { credentials: 'same-origin', headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { showLogin(); throw new Error(data.detail || 'لطفاً وارد شوید.'); }
  if (!res.ok) throw new Error(data.detail || 'خطایی رخ داد.');
  return data;
}
function showLogin() { $('appShell').classList.add('hidden'); $('loginScreen').classList.remove('hidden'); }
function showApp() { $('loginScreen').classList.add('hidden'); $('appShell').classList.remove('hidden'); }
async function boot() {
  try { await api('/api/status'); showApp(); await loadConversations(); }
  catch { showLogin(); }
}
$('loginForm').addEventListener('submit', async (e) => {
  e.preventDefault(); $('loginError').textContent = '';
  try {
    await api('/api/login', { method: 'POST', body: JSON.stringify({ username: $('username').value.trim(), password: $('password').value }) });
    $('password').value = ''; showApp(); await loadConversations();
  } catch (err) { $('loginError').textContent = err.message; }
});
$('logoutBtn').addEventListener('click', async () => {
  try { await api('/api/logout', { method: 'POST', body: '{}' }); } catch {}
  showLogin();
});

function setWelcome() {
  $('welcome').classList.remove('hidden'); $('chatView').classList.add('hidden');
  $('messages').innerHTML = ''; currentConversation = null;
  document.querySelectorAll('.history-item').forEach(x => x.classList.remove('active'));
}
$('newChatBtn').addEventListener('click', () => { setWelcome(); $('questionInput').focus(); $('sidebar').classList.remove('open'); });
$('mobileMenuBtn').addEventListener('click', () => $('sidebar').classList.toggle('open'));
document.querySelectorAll('.suggestion').forEach(btn => btn.addEventListener('click', () => { $('questionInput').value = btn.dataset.question; sendQuestion(); }));

function renderSources(sources) {
  if (!sources || !sources.length) return '';
  const wrap = document.createElement('div'); wrap.className = 'source-list';
  sources.forEach(s => {
    const a = document.createElement('a'); a.className = 'source-card'; a.target = '_blank'; a.rel = 'noopener';
    a.href = `/document#page=${s.pdf_page}`;
    const title = document.createElement('strong');
    title.textContent = s.source_type === 'user_supplied_update'
      ? `${s.article || 'تکمیل مدیر سامانه'} · ارجاع به ماده ۳`
      : `${s.article || 'بخش مرتبط'} · صفحه چاپی ${s.printed_page ?? '—'} / PDF ${s.pdf_page}`;
    const body = document.createElement('small'); body.textContent = (s.text || '').slice(0, 260) + ((s.text || '').length > 260 ? '…' : '');
    const open = document.createElement('span'); open.className = 'open-page'; open.textContent = 'مشاهده صفحه در PDF ↗';
    a.append(title, body, open); wrap.appendChild(a);
  });
  return wrap;
}
function addMessage(role, content, sources = []) {
  const row = document.createElement('div'); row.className = `message ${role}`;
  const avatar = document.createElement('div'); avatar.className = 'avatar'; avatar.textContent = role === 'assistant' ? '⚖' : 'ش';
  const body = document.createElement('div'); body.className = 'message-body';
  body.textContent = content;
  row.append(avatar, body);
  if (role === 'assistant' && sources.length) body.appendChild(renderSources(sources));
  $('messages').appendChild(row); $('chatView').scrollTop = $('chatView').scrollHeight;
}
function showTyping() {
  const row = document.createElement('div'); row.className = 'message assistant'; row.id = 'typingRow';
  const avatar = document.createElement('div'); avatar.className = 'avatar'; avatar.textContent = '⚖';
  const dots = document.createElement('div'); dots.className = 'typing'; dots.innerHTML = '<i></i><i></i><i></i>';
  row.append(avatar, dots); $('messages').appendChild(row); $('chatView').scrollTop = $('chatView').scrollHeight;
}
async function sendQuestion() {
  if (busy) return;
  const question = $('questionInput').value.trim(); if (!question) return;
  busy = true; $('sendBtn').disabled = true;
  $('questionInput').value = ''; $('questionInput').style.height = 'auto';
  $('welcome').classList.add('hidden'); $('chatView').classList.remove('hidden');
  addMessage('user', question); showTyping();
  try {
    const data = await api('/api/ask', { method: 'POST', body: JSON.stringify({ question, conversation_id: currentConversation }) });
    currentConversation = data.conversation_id;
    $('typingRow')?.remove(); addMessage('assistant', data.answer, data.sources || []);
    await loadConversations();
  } catch (err) {
    $('typingRow')?.remove(); addMessage('assistant', `متأسفانه خطایی رخ داد: ${err.message}`); toast(err.message);
  } finally { busy = false; $('sendBtn').disabled = false; $('questionInput').focus(); }
}
$('askForm').addEventListener('submit', e => { e.preventDefault(); sendQuestion(); });
$('questionInput').addEventListener('input', e => { e.target.style.height = 'auto'; e.target.style.height = Math.min(e.target.scrollHeight, 150) + 'px'; });
$('questionInput').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendQuestion(); } });

async function loadConversations() {
  const items = await api('/api/conversations');
  $('historyCount').textContent = items.length.toLocaleString('fa-IR');
  const list = $('conversationList'); list.innerHTML = '';
  if (!items.length) { const empty = document.createElement('div'); empty.className = 'empty-history'; empty.textContent = 'هنوز جست‌وجویی ثبت نشده است.\nاولین سؤال را بپرسید تا اینجا ذخیره شود.'; list.appendChild(empty); return; }
  items.forEach(item => {
    const row = document.createElement('div'); row.className = 'history-item' + (item.id === currentConversation ? ' active' : '');
    const icon = document.createElement('span'); icon.textContent = '◷'; icon.style.color = '#92959a';
    const title = document.createElement('span'); title.className = 'history-title'; title.textContent = item.title;
    const del = document.createElement('button'); del.className = 'delete-one'; del.title = 'حذف گفت‌وگو'; del.textContent = '×';
    del.addEventListener('click', async e => { e.stopPropagation(); if (!confirm('این گفت‌وگو و پاسخ‌های آن حذف شود؟')) return; await api(`/api/conversations/${item.id}`, { method: 'DELETE' }); if (currentConversation === item.id) setWelcome(); await loadConversations(); });
    row.append(icon, title, del); row.addEventListener('click', () => openConversation(item.id)); list.appendChild(row);
  });
}
async function openConversation(id) {
  try {
    const data = await api(`/api/conversations/${id}`); currentConversation = id;
    $('welcome').classList.add('hidden'); $('chatView').classList.remove('hidden'); $('messages').innerHTML = '';
    data.messages.forEach(m => addMessage(m.role, m.content, m.sources || []));
    await loadConversations(); $('sidebar').classList.remove('open');
  } catch (err) { toast(err.message); }
}
boot();
