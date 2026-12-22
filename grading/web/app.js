(() => {
  'use strict';

  const state = {
    homeworks: [],
    groups: [],
    filterGroup: '',
    filterKind: '',
    showAll: false,
    curHwId: null,
    hwDetail: null,
    stuFilter: 'all',
    stuSearch: '',
    curStuKey: null,
    curStuEdit: null,
    dirty: false,
    imgMode: 'preview', // preview | raw
    activePage: 0,      // 0 = 全部展开, 1..N = 单页
    zoom: 1.0,
    pickingQid: null,
    aiSettings: null,
  };

  const PROVIDER_LABELS = {
    agy_cli: 'Antigravity',
    codex_cli: 'Codex CLI',
    gemini_api: 'Gemini API',
    openai_api: '独立 API',
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function toast(msg, kind = '') {
    const el = document.createElement('div');
    el.className = 'toast' + (kind ? ` toast-${kind}` : '');
    el.textContent = msg;
    $('#toast-wrap').appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  let account = {};
  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { 'X-Profile': account.profile || '', 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function extractMajorQid(qid) {
    let s = String(qid || '').trim().replace(/^[Qq第]\s*/, '');
    const m = s.match(/^(\d+)/);
    if (m) return m[1];
    return s.split(/[\(（\-_.]/)[0].trim() || s;
  }

  function calcOfficialScore(c, w, h) {
    const tot = c + w + h;
    if (tot <= 0) return null;
    return Math.floor(((c + 0.5 * h) / tot) * 100 + 0.5);
  }

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // ---------------- 弹窗工具 ----------------
  function openModal(title, bodyHtml, buttons) {
    $('#modal-title').textContent = title;
    $('#modal-body').innerHTML = bodyHtml;
    const foot = $('#modal-foot');
    foot.innerHTML = '';
    for (const b of buttons) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = b.cls || 'btn btn-secondary';
      btn.textContent = b.text;
      btn.onclick = () => b.onClick && b.onClick();
      foot.appendChild(btn);
    }
    const dlg = $('#modal-dialog');
    if (!dlg.open) dlg.showModal();
  }

  function closeModal() {
    const dlg = $('#modal-dialog');
    if (dlg.open) dlg.close();
  }

  let watching = '';
  const stages = {read:'独立读图',grade:'判分',verify:'验算',review:'高清复判',save:'保存草稿'};

  function paintJob(t) {
    const running = t.status==='running';
    const active = t.active || [];
    $('#job').classList.remove('hidden');
    $('#job').classList.toggle('is-running', running);
    $('#job').classList.toggle('has-issue',t.status==='error'||!!t.failed);
    const names = Object.keys(stages).filter(k=>active.some(a=>a.stages[k]?.state==='running')).map(k=>stages[k]);
    $('#job-expand').textContent = !running ? ({cancelled:'已取消',error:'批改失败'}[t.status] || (t.failed?'部分失败':'批改完成')) :
      t.cancelling?'正在取消':names.join(' · ') || '准备批改';
    const pct = t.percent || 0;
    $('#job-pct').textContent=pct+'%';
    $('.job-track').setAttribute('aria-valuenow',String(pct));
    $('#job-fill').style.width=pct+'%';
    $('#job-time').textContent=[Math.floor(t.elapsed/60),t.elapsed%60].map(x=>String(x).padStart(2,'0')).join(':');
    const countText='已保存 '+(t.saved || 0)+' / '+(t.total || '…')+(t.failed?' · '+t.failed+' 失败':'');
    if($('#job-count').textContent!==countText)$('#job-count').textContent=countText;
    $('#job-stop').classList.toggle('hidden',!running);
    $('#job-stop').disabled=!!t.cancelling;
    $('#job-result').classList.toggle('hidden',running);
    $('#job-close').classList.toggle('hidden',running);
    $('#job-detail').innerHTML = !running ?
      esc(t.message)+(t.result?.errors?.length?' · '+esc(t.result.errors[0].error):'') :
      t.cancelling?'停止后续调用，等待当前工作退出。已经保存的草稿会保留。':
      active.map(row=>{
        const steps=Object.entries(stages).map(([key,label])=>{
          const status=row.stages[key]?.state||'waiting';
          const duration=['done','running'].includes(status)?' '+row.stages[key].seconds+'s':'';
          const symbol={done:'✓ ',skipped:'跳过 ',failed:'失败 ',running:'',waiting:''}[status];
          return `<span class="phase ${status}">${symbol}${label}${duration}</span>`;
        }).join('');
        const meta=Object.entries(row.stages).filter(([,v])=>v.state==='running' && (v.images||v.model)).map(([k,v])=>
          stages[k]+' '+(v.model || '默认模型')+' · '+v.images+' 张图').join('　');
        return `<div class="job-row"><b>${esc(row.name)}</b><div class="phases">${steps}</div><span>${esc(meta)}</span></div>`;
      }).join('') || esc(t.message);
  }

  async function followGrade(id) {
    if(!id || watching===id)return;
    watching=id;
    sessionStorage.setItem('grade-job',account.profile+'|'+id);
    $('#job-detail').hidden=false;
    $('#job-expand').setAttribute('aria-expanded','true');
    $('#job-expand').onclick=()=>{
      $('#job-detail').hidden=!$('#job-detail').hidden;
      $('#job-expand').setAttribute('aria-expanded',String(!$('#job-detail').hidden));
    };
    $('#job-close').onclick=()=>$('#job').classList.add('hidden');
    $('#job-stop').onclick=async()=>{
      if(!confirm('停止当前批改？已经保存的草稿会保留。'))return;
      try {
        await api('/api/task/cancel',{method:'POST',body:JSON.stringify({id})});
        $('#job-stop').disabled=true;
      }catch(e){toast(e.message,'err');}
    };
    let task;
    while(watching===id){
      try {
        task=await api('/api/task/'+id);
        if(task.percent===undefined){
          task.active=[];
          task.elapsed=Math.max(0,Math.floor(Date.now()/1000-task.created_at));
          task.percent=task.total?Math.round(100*task.progress/task.total):0;
          task.saved=task.result?.graded||0;
          task.zid=state.curHwId;
          task.legacy=true;
        }
        paintJob(task);
        if(task.legacy)$('#job-stop').disabled=true;
        if(task.status!=='running')break;
      } catch(e) {
        if(e.message.includes('任务不存在')){
          sessionStorage.removeItem('grade-job');
          watching='';$('#job').classList.add('hidden');return;
        }
        $('#job-detail').textContent='连接暂时中断，正在重试…';
      }
      await new Promise(resolve=>setTimeout(resolve,650));
    }
    if(watching!==id)return;
    watching='';
    sessionStorage.removeItem('grade-job');
    const result=task.result||{};
    const timing=result.usage?.length===1?result.usage[0].times:null;
    const timingText=timing?'<p>'+Object.entries(timing).map(([k,v])=>stages[k]+' '+v+' 秒').join(' · ')+'</p>':'';
    $('#job-result').onclick=()=>openModal(task.label,
      '<p>'+esc(task.message)+'</p>'+timingText+usageSummary(result.usage)+
      (result.errors||[]).map(x=>'<p>'+esc(x.studentName)+' · '+esc(x.error)+'</p>').join(''),
      [{text:'关闭',onClick:closeModal},{text:'查看草稿',cls:'btn btn-primary',onClick:()=>{closeModal();openHomework(task.zid,false);}}]);
    if(state.curHwId===task.zid && !state.dirty){
      const detail=await api('/api/homework/'+task.zid);
      if(state.curHwId!==task.zid || state.dirty || watching)return;
      state.hwDetail=detail;
      renderStudentList();renderAnswerStatusBar();
      if(state.curStuKey)selectStudent(state.curStuKey);
    } else if(!state.curHwId)loadHomeworks();
  }

  async function beginGrade(payload) {
    if(watching)return toast('已有批改任务在运行','err');
    $('#job').classList.remove('hidden');
    paintJob({status:'running',elapsed:0,message:'正在准备答案和原图…'});
    $('#job-stop').disabled=true;
    let resp;
    try{resp=await api('/api/ai/grade',{method:'POST',body:JSON.stringify(payload)});}
    catch(e){$('#job').classList.add('hidden');throw e;}
    followGrade(resp.taskId).catch(e=>toast(e.message,'err'));
  }

  async function pollTask(taskId, title) {
    openModal(title, '<div id="task-msg">正在执行…</div><div class="progress-track"><div id="task-bar" class="progress-fill" style="width:15%"></div></div>', []);
    while (true) {
      await new Promise((r) => setTimeout(r, 700));
      const t = await api(`/api/task/${taskId}`);
      const msgEl = $('#task-msg');
      const barEl = $('#task-bar');
      if (msgEl) msgEl.textContent = t.message || '';
      if (barEl) {
        const pct = t.total > 0 ? Math.max(8, Math.round((t.progress / t.total) * 100)) : 45;
        barEl.style.width = `${t.status === 'done' ? 100 : pct}%`;
      }
      if (t.status === 'done') {
        return t;
      }
      if (t.status === 'error') {
        throw new Error(t.error || t.message || '后台任务失败');
      }
    }
  }

  // ---------------- 加载作业框列表与缓存统计 ----------------
  async function loadCacheBadge() {
    try {
      const c = await api('/api/cache');
      $('#cache-mb').textContent = String(c.total_mb);
    } catch (_) {}
  }

  async function loadHomeworks() {
    const badge = $('#conn-badge');
    badge.className = 'status-pill status-loading';
    badge.textContent = '正在同步爱问云…';
    $('#hw-list').innerHTML = '<div class="empty-state"><p>正在读取爱问云作业框…</p></div>';
    try {
      const data = await api(`/api/homeworks?days=14&all=${state.showAll ? 1 : 0}`);
      state.homeworks = data.items || [];
      state.groups = data.groups || [];
      if (data.online) {
        badge.className = 'status-pill status-online';
        badge.textContent = '爱问云已连接';
      } else {
        badge.className = 'status-pill status-offline';
        badge.textContent = '离线模式（仅看本地）';
        if (data.online_error) toast(`爱问云离线：${data.online_error}`, 'err');
      }
      renderGroupSelect();
      renderHomeworkList();
      loadCacheBadge();
    } catch (err) {
      badge.className = 'status-pill status-offline';
      badge.textContent = '连接失败';
      $('#hw-list').innerHTML = `<div class="empty-state"><p>${esc(err.message)}</p></div>`;
    }
  }

  function renderGroupSelect() {
    const sel = $('#filter-group');
    const prev = state.filterGroup;
    sel.innerHTML = '<option value="">全部班级</option>' +
      state.groups.map((g) => `<option value="${esc(g)}" ${g === prev ? 'selected' : ''}>${esc(g)}</option>`).join('');
  }

  function renderHomeworkList() {
    const list = $('#hw-list');
    const filtered = state.homeworks.filter((h) => {
      if (state.filterGroup && h.groupName !== state.filterGroup) return false;
      if (state.filterKind && h.kind !== state.filterKind) return false;
      return true;
    });
    $('#hw-count').textContent = `${filtered.length} 个`;
    if (!filtered.length) {
      list.innerHTML = '<div class="empty-state"><p>当前筛选下没有待批作业框。可勾选顶部「含已批完」查看历史框。</p></div>';
      return;
    }
    const byGroup = new Map();
    for (const h of filtered) {
      if (!byGroup.has(h.groupName)) byGroup.set(h.groupName, []);
      byGroup.get(h.groupName).push(h);
    }
    let html = '';
    for (const [gname, arr] of byGroup.entries()) {
      html += `<div class="hw-group-label">${esc(gname)}</div>`;
      for (const h of arr) {
        const loc = h.local || {};
        const c = loc.counts || {};
        let chips = '';
        if (loc.has_plan) {
          if (c.ready) chips += `<span class="dot-chip dot-ready">待交 ${c.ready}</span>`;
          if (c.skipped) chips += `<span class="dot-chip dot-hold">待复核 ${c.skipped}</span>`;
          if (c.submitted) chips += `<span class="dot-chip dot-done">已交 ${c.submitted}</span>`;
        } else if (loc.pulled) {
          chips += `<span class="dot-chip dot-pull">已拉原图 ${loc.pulled_count} 人（待AI批改）</span>`;
        } else {
          chips += `<span class="dot-chip dot-pull">未拉图 · 点此拉取</span>`;
        }
        html += `
          <button type="button" class="hw-card" data-zid="${esc(h.zuoyeId)}">
            <div class="hw-card-top">
              <span class="hw-title">${esc(h.title)}</span>
              <span class="kind-tag kind-${esc(h.kind)}">${esc(h.kind)}</span>
            </div>
            <div class="hw-stats">
              <span>待批 <strong>${h.ungraded}</strong> / 已交 ${h.submitted_remote}</span>
              <span>共 ${h.total_students} 人</span>
            </div>
            <div class="hw-dots">${chips}</div>
          </button>`;
      }
    }
    list.innerHTML = html;
    $$('.hw-card').forEach((btn) => {
      btn.onclick = () => openHomework(btn.dataset.zid);
    });
  }

  // ---------------- 打开单个作业框 ----------------
  async function openHomework(zid, autoPullIfEmpty = true) {
    if (state.dirty && !confirm('当前学生有未保存的修改，确定切换作业框吗？')) return;
    state.dirty = false;
    $('.app-shell').classList.remove('home');
    state.curHwId = zid;
    state.curStuKey = null;
    state.curStuEdit = null;
    $('#pane-hw-list').classList.add('hidden');
    $('#pane-stu-list').classList.remove('hidden');
    $('#stu-list').innerHTML = '<div class="empty-state"><p>加载学生列表…</p></div>';

    try {
      let det = await api(`/api/homework/${zid}`);
      if (!det.pulled && autoPullIfEmpty) {
        const hwMeta = state.homeworks.find((h) => h.zuoyeId === zid);
        const ok = await new Promise((resolve) => {
          $('#modal-dialog').addEventListener('close',()=>resolve(false),{once:true});
          openModal(
            '拉取待批改原图',
            `<p>作业框 <strong>${esc(hwMeta ? hwMeta.title : zid)}</strong> 尚未拉取到本地。</p><p>是否立即从爱问云零 Token 拉取全部待批学生原图并预处理？</p>`,
            [
              { text: '取消', cls: 'btn btn-secondary', onClick: () => { closeModal(); resolve(false); } },
              { text: '立即拉取原图', cls: 'btn btn-primary', onClick: () => { closeModal(); resolve(true); } },
            ],
          );
        });
        if (!ok) {
          $('#btn-back-hw').click();
          return;
        }
        if (ok) {
          await triggerPull(zid);
          det = await api(`/api/homework/${zid}`);
        }
      }
      state.hwDetail = det;
      $('#cur-hw-title').textContent = det.title || zid;
      $('#cur-hw-title').title = det.title || zid;
      const noteEl = $('#cur-hw-note');
      if (det.assignment_notes && det.assignment_notes.length) {
        noteEl.textContent = '布置说明：' + det.assignment_notes.join('；');
        noteEl.classList.remove('hidden');
      } else {
        noteEl.classList.add('hidden');
      }
      renderAnswerStatusBar();
      renderStudentList();
      if (det.students && det.students.length) {
        // 优先选中第一个留师或待交学生
        const first = det.students.find((s) => !s.submitted && s.skip) || det.students.find((s) => !s.submitted) || det.students[0];
        selectStudent(String(first.studentId));
      } else {
        clearStudentView();
      }
    } catch (err) {
      toast(`打开作业失败：${err.message}`, 'err');
    }
  }

  async function triggerPull(zid) {
    const resp = await api('/api/pull', { method: 'POST', body: JSON.stringify({ zuoyeId: zid }) });
    await pollTask(resp.taskId, '正在拉取高清原图并预处理');
    closeModal();
    toast('拉取与预处理完成', 'ok');
    loadCacheBadge();
  }

  function getFilteredStudents() {
    const det = state.hwDetail;
    if (!det || !det.students) return [];
    const kw = state.stuSearch.trim().toLowerCase();
    return det.students.filter((s) => {
      if (kw && !String(s.studentName).toLowerCase().includes(kw) && !String(s.studentId).includes(kw)) return false;
      if (state.stuFilter === 'hold') return !s.submitted && s.skip && s.has_draft;
      if (state.stuFilter === 'ready') return !s.submitted && !s.skip;
      if (state.stuFilter === 'done') return s.submitted;
      return true;
    });
  }

  function displayName(s) {
    return state.hwDetail.students.filter(t=>t.studentName===s.studentName).length>1 ?
      s.studentName+' · '+s.studentId : s.studentName;
  }

  function renderStudentList() {
    const det = state.hwDetail;
    const all = (det && det.students) || [];
    const hold = all.filter((s) => s.has_draft && !s.submitted && s.skip).length;
    $('#progress').textContent = '已生成 ' + all.filter(s=>s.has_draft).length + ' / ' + all.length + ' 份草稿';
    $('#risk').disabled = !hold;
    $('#compare').disabled = !all.some(s => s.questions?.length);
    const ready = all.filter((s) => !s.submitted && !s.skip).length;
    const done = all.filter((s) => s.submitted).length;
    $('#cnt-all').textContent = String(all.length);
    $('#cnt-hold').textContent = String(hold);
    $('#cnt-ready').textContent = String(ready);
    $('#cnt-done').textContent = String(done);
    $('#batch-ready-num').textContent = String(ready);
    const batchBtn = $('#btn-batch-submit');
    if (ready > 0) {
      batchBtn.disabled = false;
      batchBtn.innerHTML = `批量提交 (<span id="batch-ready-num">${ready}</span> 人)`;
    } else if (done > 0) {
      batchBtn.disabled = false;
      batchBtn.innerHTML = `重新批量提交 (<span id="batch-ready-num">${done}</span> 人)`;
    } else {
      batchBtn.disabled = true;
      batchBtn.innerHTML = `批量提交 (<span id="batch-ready-num">0</span> 人)`;
    }

    const list = $('#stu-list');
    const arr = getFilteredStudents();
    if (!arr.length) {
      list.innerHTML = '<div class="empty-state"><p>此分组下暂无学生</p></div>';
      return;
    }
    list.innerHTML = arr.map((s) => {
      const key = String(s.studentId);
      const isAct = key === state.curStuKey;
      const cls = ['stu-item', `light-${s.traffic_light || 'green'}`];
      if (s.submitted) cls.push('is-done');
      if (isAct) cls.push('active');
      const sub = s.submitted
        ? '已提交'
        : !s.has_draft ? '待批改' : (s.skip ? `待复核 · ${s.hold_reason || '暂不提交'}` : (s.has_plan ? '可提交' : '未生成AI计划'));
      const scText = s.score !== null && s.score !== undefined ? `${s.score}` : '--';
      return `
        <button type="button" class="${cls.join(' ')}" data-sid="${esc(key)}">
          <div style="min-width:0;flex:1">
            <div class="stu-item-name">${esc(displayName(s))}</div>
            <div class="stu-item-sub">${esc(sub)}</div>
          </div>
          <div class="stu-item-score ${scText === '--' ? 'muted' : ''}">${esc(scText)}</div>
        </button>`;
    }).join('');
    $$('.stu-item').forEach((b) => {
      b.onclick = () => selectStudent(b.dataset.sid);
    });
  }

  function clearStudentView() {
    $('#photo-wrap').classList.add('hidden');
    $('#empty-stage').classList.remove('hidden');
    $('#inspector-body').classList.add('hidden');
    $('#inspector-footer').classList.add('hidden');
    $('#inspector-empty').classList.remove('hidden');
  }

  // ---------------- 选中学生与编辑状态 ----------------
  function selectStudent(sidStr) {
    if (state.dirty && state.curStuKey && state.curStuKey !== sidStr) {
      if (!confirm('当前学生有未保存的修改，是否放弃修改并切换学生？')) return;
    }
    const stu = (state.hwDetail.students || []).find((s) => String(s.studentId) === sidStr);
    if (!stu) return;
    state.curStuKey = sidStr;
    state.dirty = false;
    state.pickingQid = null;
    state.activePage = 0;
    // 深拷贝一份可编辑副本
    state.curStuEdit = JSON.parse(JSON.stringify({
      studentId: stu.studentId,
      studentName: stu.studentName,
      zuoyesId: stu.zuoyesId, revision: stu.revision, source_file: stu.source_file, answer_version: stu.answer_version, confidence: stu.confidence,
      traffic_light: stu.traffic_light || 'green',
      skip: !!stu.skip,
      hold_reason: stu.hold_reason || '',
      grade: stu.grade || '-',
      needs_revision: !!stu.needs_revision,
      score: stu.score,
      score_override: !!stu.score_override,
      comment: stu.final_comment || stu.raw_comment || '',
      questions: stu.questions || [],
      stamps: stu.stamps || [],
      pen_strokes: stu.pen_strokes || [],
      page_transforms: stu.page_transforms || [],
      coord_space: stu.coord_space || 'prepped',
      pages: stu.pages || [],
      flags: stu.flags || [],
      submitted: !!stu.submitted,
      submit_audit: stu.submit_audit || null,
      has_draft: !!stu.has_draft,
    }));
    renderStudentList();
    renderViewer();
    renderInspector();
  }

  function setDirty(flag) {
    state.dirty = flag;
    const el = $('#dirty-indicator');
    if (flag) {
      el.textContent = '● 有未保存修改（按 Ctrl+S 保存刷新预演图）';
      el.classList.add('unsaved');
    } else {
      el.textContent = '已与本地草稿同步';
      el.classList.remove('unsaved');
    }
  }

  // ---------------- 画布渲染（照片 + 缩放 + 旋转 + 点图移章） ----------------
  function renderViewer() {
    const stu = state.curStuEdit;
    if (!stu) return clearStudentView();
    $('#empty-stage').classList.add('hidden');
    $('#photo-wrap').classList.remove('hidden');

    // 页码 tab
    const pages = stu.pages || [];
    const tabs = $('#page-tabs');
    let tabHtml = `<button type="button" class="page-tab ${state.activePage === 0 ? 'active' : ''}" data-p="0">全部 (${pages.length}页)</button>`;
    for (const p of pages) {
      tabHtml += `<button type="button" class="page-tab ${state.activePage === p.page ? 'active' : ''}" data-p="${p.page}">第 ${p.page} 页</button>`;
    }
    tabs.innerHTML = tabHtml;
    $$('.page-tab').forEach((b) => {
      b.onclick = () => { state.activePage = Number(b.dataset.p); renderViewer(); };
    });

    // 点图提示
    const hint = $('#stamp-pick-hint');
    if (state.pickingQid) {
      $('#pick-qid').textContent = state.pickingQid;
      hint.classList.remove('hidden');
    } else {
      hint.classList.add('hidden');
    }

    $('#zoom-label').textContent = `${Math.round(state.zoom * 100)}%`;

    const showPages = state.activePage === 0 ? pages : pages.filter((p) => p.page === state.activePage);
    const wrap = $('#photo-wrap');
    const baseWidth = Math.max(320, Math.round(($('#canvas-stage').clientWidth - 64) * state.zoom));
    wrap.innerHTML = showPages.map((p) => {
      const url = state.pickingQid ? (p.hd_url || p.prepped_url) : state.imgMode === 'preview'
        ? (p.preview_url || p.prepped_url || p.raw_url)
        : (p.raw_url || p.prepped_url);
      const tf = (stu.page_transforms || []).find((t) => Number(t.page) === p.page);
      const rot = tf ? Number(tf.rotate_deg || 0) : 0;
      const modeLabel = (state.imgMode === 'preview' && p.preview_url) ? '批注预览' : '原始提交图';
      return `
        <div class="photo-card">
          <div class="photo-cap">
            <span>第 ${p.page} 页 · ${modeLabel}${rot ? `（已设顺时针旋转 ${rot}°）` : ''}</span>
            <span>${(p.flags || []).join(' / ')}</span>
          </div>
          <div class="photo-img-box ${state.pickingQid ? 'picking' : ''}" data-page="${p.page}">
            <img src="${esc(url)}" alt="第 ${p.page} 页作业" style="width:${baseWidth}px" draggable="false" />
          </div>
        </div>`;
    }).join('');

    // 点图移章事件
    if (state.pickingQid) {
      $$('.photo-img-box').forEach((box) => {
        box.onclick = (ev) => {
          const rect = box.querySelector('img').getBoundingClientRect();
          const xPct = Math.max(0, Math.min(100, ((ev.clientX - rect.left) / rect.width) * 100));
          const yPct = Math.max(0, Math.min(100, ((ev.clientY - rect.top) / rect.height) * 100));
          const pno = Number(box.dataset.page);
          const qid = state.pickingQid;
          let st = (stu.stamps || []).find((s) => String(s.qid) === String(qid));
          const q = (stu.questions || []).find((x) => String(x.qid) === String(qid));
          const mark = q && q.verdict === 'correct' ? 'correct' : (q && q.verdict === 'half' ? 'half' : 'wrong');
          stu.stamps=stu.stamps.filter(m=>m.qid!==qid||m===st);
          if (!st) {
            st = { qid, page: pno, x_pct: Math.round(xPct), y_pct: Math.round(yPct), mark };
            stu.stamps.push(st);
          } else {
            st.page = pno;
            st.x_pct = Math.round(xPct * 10) / 10;
            st.y_pct = Math.round(yPct * 10) / 10;
          }
          st.coord_space='prepped';
          state.pickingQid = null;
          setDirty(true);
          toast(`已将第 ${qid} 题印章移至第 ${pno} 页 (${st.x_pct}%, ${st.y_pct}%)，按保存草稿刷新预演图`, 'ok');
          renderViewer();
          renderInspector();
        };
      });
    }
  }

  // ---------------- 右栏批改面板 ----------------
  function recomputeFromQuestions() {
    const stu = state.curStuEdit;
    if (!stu) return;
    let c = 0, w = 0, h = 0;
    const qMap = {};
    for (const q of stu.questions || []) {
      const v = String(q.verdict || 'missing').toLowerCase();
      qMap[String(q.qid)] = v;
      if (v === 'correct') c++;
      else if (v === 'half') h++;
      else if (v === 'wrong') w++;
    }
    for (const st of stu.stamps || []) {
      if (st.qid && ['correct','half','wrong'].includes(qMap[String(st.qid)])) {
        const v = qMap[String(st.qid)];
        st.mark = v === 'correct' ? 'correct' : (v === 'half' ? 'half' : 'wrong');
      }
    }
    const sc = c+w+h===stu.questions.length ? calcOfficialScore(c, w, h) : null;
    if (!stu.score_override) {
      stu.score = sc;
    }
    $('#insp-score-big').textContent = stu.score !== null && stu.score !== undefined ? `${stu.score}` : '--';
    $('#insp-counts').textContent = `${c}对 · ${h}半 · ${w}错`;
    $('#f-score').value = stu.score !== null && stu.score !== undefined ? String(stu.score) : '';
  }

  function formatCommentLines(bodyText) {
    const out = [];
    for (const rawLine of String(bodyText || '').replace(/\r\n/g, '\n').split('\n')) {
      const s = rawLine.trim();
      if (!s) continue;
      for (const part of s.split(/[;；。]\s*(?=第\s*\d+\s*题)/)) {
        const p = part.trim();
        if (!p) continue;
        out.push(p.replace(/^(第\s*\d+\s*题)\s*[:：]?\s*/, '$1：'));
      }
    }
    return out.join('\n');
  }

  function rebuildCommentPrefix(forceCleanAllOk = false) {
    const stu = state.curStuEdit;
    const prefix = (state.hwDetail && state.hwDetail.quick_prefix) || '本次作业的错题题号为：';
    const seen = new Set();
    const majors = [];
    for (const q of stu.questions || []) {
      const v = String(q.verdict || '').toLowerCase();
      if (v === 'wrong' || v === 'half') {
        const mq = extractMajorQid(q.qid);
        if (mq && !seen.has(mq)) {
          seen.add(mq);
          majors.push(mq);
        }
      }
    }
    const head = prefix + (majors.length ? majors.join(' ') : '无');
    if (forceCleanAllOk && !majors.length) {
      stu.comment = head;
      $('#f-comment').value = head;
      setDirty(true);
      return;
    }
    // 剥离旧前缀首行，保留后面的老师评语并自动按题换行
    const lines = String($('#f-comment').value || '').split(/\r?\n/);
    const prefixCore = prefix.replace(/[：:]$/, '');
    if (lines.length && lines[0].startsWith(prefixCore)) {
      lines.shift();
    }
    const body = formatCommentLines(lines.join('\n'));
    const full = body ? `${head}\n${body}` : head;
    stu.comment = full;
    $('#f-comment').value = full;
    setDirty(true);
  }

  function renderInspector() {
    const stu = state.curStuEdit;
    if (!stu) return clearStudentView();
    $('#inspector-empty').classList.add('hidden');
    $('#inspector-body').classList.remove('hidden');
    $('#inspector-footer').classList.remove('hidden');

    $('#insp-name').textContent = displayName(stu);
    const badge = $('#insp-status-badge');
    if (stu.submitted) {
      badge.className = 'badge badge-done';
      badge.textContent = stu.submit_audit?.score_after != null ? '线上 '+stu.submit_audit.score_after+' 分' : '已提交';
    } else if (stu.skip) {
      badge.className = `badge ${stu.traffic_light === 'red' ? 'badge-red' : 'badge-hold'}`;
      badge.textContent = '待复核';
    } else {
      badge.className = 'badge badge-ready';
      badge.textContent = '可提交';
    }
    $('#insp-meta').textContent = (stu.submitted?'本地草稿 · ':'')+({high:'高可信 · ',medium:'中可信 · ',low:'低可信 · ',photo_bad:'照片待核 · '}[stu.confidence]||'')+`${stu.pages.length} 页${stu.flags.length ? ' · 质检：' + stu.flags.join(', ') : ''}`;

    // 留师跳过开关
    $('#f-skip').checked = !!stu.skip;
    $('#f-hold-reason').value = stu.hold_reason || '';
    $('#hold-banner').classList.toggle('active', !!stu.skip);
    $('#f-hold-reason').classList.toggle('hidden', !stu.skip);

    // 逐题列表
    const qWrap = $('#q-list');
    if (!stu.questions.length) {
      qWrap.innerHTML = '<div class="empty-state" style="padding:12px"><p>暂无题目清单。可点左侧「复制AI词」交给 AI 批改，或点右上「+ 补录题目」手工打分。</p></div>';
    } else {
      qWrap.innerHTML = stu.questions.map((q, idx) => {
        const v = String(q.verdict || 'missing').toLowerCase();
        const isC = v === 'correct';
        const isH = v === 'half';
        const isW = v === 'wrong';
        const pinAct = state.pickingQid === String(q.qid) ? 'active' : '';
        return `
          <div class="q-row" data-qidx="${idx}">
            <div class="q-id">${esc(q.qid)}</div>
            <div style="min-width:0">
              <div class="q-ans" title="${esc(q.student_answer)}">${esc(q.student_answer || '—')}</div>
              ${q.alerts?.length ? `<div class="warning">${esc(q.alerts.join(' · '))}</div>` : ''}
              ${q.expected ? `<div class="q-note">标准 ${esc(q.expected)} · ${esc({correct:'验算对',wrong:'验算错',half:'验算半对'}[q.check] || '人工核查')}</div>` : ''}
              ${q.note ? `<div class="q-note">${esc(q.note)}</div>` : ''}
            </div>
            <div class="q-btns">
              <button type="button" class="vbtn ${isC ? 'on-correct' : ''}" data-v="correct" title="判对">✓</button>
              <button type="button" class="vbtn ${isH ? 'on-half' : ''}" data-v="half" title="判半对">½</button>
              <button type="button" class="vbtn ${isW ? 'on-wrong' : ''}" data-v="wrong" title="判错">✗</button>
              <button type="button" class="btn-xs remove-q" title="移除该题及对应印章">−</button>
              <button type="button" class="btn-pin ${pinAct}" data-pin="${esc(q.qid)}" title="点击后在左侧图上点选印章落点">◎</button>
            </div>
          </div>`;
      }).join('');

      $$('.q-row').forEach((row) => {
        const qi = Number(row.dataset.qidx);
        row.querySelectorAll('.vbtn').forEach((b) => {
          b.onclick = () => {
            stu.questions[qi].verdict = b.dataset.v;
            stu.questions[qi].teacher_checked = true;
            stu.score_override = false;
            setDirty(true);
            renderInspector();
            rebuildCommentPrefix(false);
          };
        });
        row.querySelector('.remove-q').onclick=()=>{
          const id=stu.questions[qi].qid;
          if(!confirm('移除第 '+id+' 题及对应印章？'))return;
          stu.questions.splice(qi,1);
          stu.stamps=stu.stamps.filter(st=>st.qid!==id);
          stu.score_override=false;
          state.pickingQid=null;
          renderViewer();renderInspector();rebuildCommentPrefix(false);
        };
        const pin = row.querySelector('.btn-pin');
        if (pin) {
          pin.onclick = () => {
            state.pickingQid = state.pickingQid === pin.dataset.pin ? null : pin.dataset.pin;
            renderViewer();
            renderInspector();
          };
        }
      });
    }

    $('#f-comment').value = stu.comment || '';
    $('#f-grade').value = stu.grade || '-';
    $('#f-rev').checked = !!stu.needs_revision;
    recomputeFromQuestions();
    setDirty(state.dirty);

    const subBtn = $('#btn-submit-one');
    subBtn.textContent = stu.submitted ? '重新提交此人' : '提交此人';
  }

  // ---------------- 保存草稿 & 提交爱问云 ----------------
  async function saveCurrentStudent() {
    const stu = state.curStuEdit;
    if (!stu || !state.curHwId) return false;
    $('#btn-save').disabled = true;
    try {
      const resp = await api('/api/student/save', {
        method: 'POST',
        body: JSON.stringify({
          zuoyeId: state.curHwId,
          student: {
            studentId: stu.studentId, revision: stu.revision, source_file: stu.source_file, answer_version: stu.answer_version, zuoyesId: stu.zuoyesId,
            studentName: stu.studentName,
            traffic_light: stu.skip ? (stu.traffic_light === 'red' ? 'red' : 'yellow') : 'green',
            skip: stu.skip,
            hold_reason: stu.hold_reason,
            grade: stu.grade,
            needs_revision: stu.needs_revision,
            score: stu.score,
            score_override: stu.score_override,
            comment: stu.comment,
            questions: stu.questions,
            stamps: stu.stamps,
            pen_strokes: stu.pen_strokes,
            page_transforms: stu.page_transforms,
            coord_space: stu.coord_space,
          },
        }),
      });
      // 用后端最新重建的 student 刷新本地详情与预演图
      if (resp.student) {
        const idx = state.hwDetail.students.findIndex((s) => String(s.studentId) === String(stu.studentId));
        if (idx >= 0) state.hwDetail.students[idx] = resp.student;
      }
      state.dirty = false;
      selectStudent(String(stu.studentId));
      toast('草稿已保存，预演图已刷新', 'ok');
      return true;
    } catch (err) {
      toast(`保存失败：${err.message}`, 'err');
      return false;
    } finally {
      $('#btn-save').disabled = false;
    }
  }

  async function submitCurrentStudent() {
    const stu = state.curStuEdit;
    if (!stu || !state.curHwId) return;
    if (state.dirty) {
      const saved = await saveCurrentStudent();
      if (!saved) return;
    }
    const cur = state.curStuEdit;
    if (cur.skip || !cur.revision) return toast(cur.hold_reason || '请完成复核并保存草稿', 'err');
    const isRegrade = !!cur.submitted;
    const html = `
      <p>即将把 <strong>${esc(displayName(cur))}</strong> 的批改结果正式提交到爱问云：</p>
      <ul style="padding-left:18px;line-height:1.8">
        <li>得分：<strong>${esc(cur.score ?? '--')}</strong> 分（评优：${esc(cur.grade)}，${cur.needs_revision ? '勾选需要订正' : '不勾选订正 → 已完成'}）</li>
        <li>评语：<div style="background:#f6f5f1;padding:6px 8px;border-radius:5px;white-space:pre-wrap;margin-top:4px">${esc(cur.comment)}</div></li>
        ${cur.skip ? '<li style="color:#b45309"><strong>提示：</strong>该生当前标为“留师验证”，点确认后将直接正式提交。</li>' : ''}
        ${isRegrade ? '<li style="color:#dc2626"><strong>提示：</strong>该生此前已提交过，本次将覆写更新。</li>' : ''}
      </ul>
    `;
    openModal('确认正式提交到爱问云', html, [
      { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
      {
        text: '确认正式提交',
        cls: 'btn btn-primary',
        onClick: async () => {
          const ignoreLock = !!$('#chk-ignore-lock')?.checked;
          closeModal();
          $('#btn-submit-one').disabled = true;
          try {
            const resp = await api('/api/student/submit', {
              method: 'POST',
              body: JSON.stringify({
                zuoyeId: state.curHwId,
                studentId: cur.studentId, revision: cur.revision,
                studentName: cur.studentName,
                confirm: true,
                allow_regrade: isRegrade,
                ignore_lock: ignoreLock,
              }),
            });
            const r = resp.result || {};
            if (r.skipped) {
              toast(`已跳过：${r.reason}`, 'err');
            } else {
              toast(`已提交 ${cur.studentName}：状态 ${r.status_after}，得分 ${r.score_after}（${r.elapsed_s}s）`, 'ok');
              state.hwDetail = await api(`/api/homework/${state.curHwId}`);
              selectStudent(String(cur.studentId));
            }
          } catch (err) {
            toast(`提交失败：${err.message}`, 'err');
          } finally {
            $('#btn-submit-one').disabled = false;
          }
        },
      },
    ]);
  }

  async function batchSubmitHomework() {
    if (!state.hwDetail || !state.curHwId) return;
    if (state.dirty) {
      const saved = await saveCurrentStudent();
      if (!saved) return;
    }
    const all = state.hwDetail.students || [];
    const ready = all.filter((s) => !s.submitted && !s.skip);
    const doneNonSkip = all.filter((s) => s.submitted && !s.skip);
    const held = all.filter((s) => s.skip);
    const defaultRegrade = false;
    if (!ready.length && !doneNonSkip.length) {
      toast('当前班没有可批量提交的非跳过学生', 'err');
      return;
    }

    const renderPreviewList = (allowRegrade) => {
      const targets = allowRegrade ? all.filter((s) => !s.skip) : ready;
      return `
        <p>即将提交 <strong>${targets.length} 名</strong> 学生到爱问云${allowRegrade ? '（<span style="color:#dc2626">含重新覆盖已提交学生</span>）' : ''}：</p>
        <div style="background:#ecfdf3;padding:8px 10px;border-radius:6px;margin-bottom:10px;line-height:1.7">
          ${targets.length ? targets.map((s) => `${esc(displayName(s))}（${s.score ?? '--'}分${s.submitted ? '·重提' : ''}）`).join('、') : '无'}
        </div>`;
    };

    const html = `
      <div id="batch-target-preview">${renderPreviewList(defaultRegrade)}</div>
      ${held.length ? `<p>以下 <strong>${held.length} 名</strong> 待复核学生将被<strong>安全跳过不提交</strong>：</p><div style="background:#fffbeb;padding:8px 10px;border-radius:6px;margin-bottom:10px">${held.map((s) => `${esc(displayName(s))}（${esc(s.hold_reason || '留师验证')}）`).join('；')}</div>` : ''}
      <div style="display:flex;flex-direction:column;gap:6px">
        ${doneNonSkip.length ? `<label class="chk-inline"><input type="checkbox" id="chk-batch-regrade" ${defaultRegrade ? 'checked' : ''} /> <strong>包含已提交的 ${doneNonSkip.length} 名学生（重新覆盖提交）</strong></label>` : ''}
      </div>
    `;
    openModal(defaultRegrade ? '确认重新批量提交' : '确认批量正式提交', html, [
      { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
      {
        text: '确认执行批量提交',
        cls: 'btn btn-primary',
        onClick: async () => {
          const ignoreLock = !!$('#chk-batch-lock')?.checked;
          const allowRegrade = !!$('#chk-batch-regrade')?.checked;
          const targetCnt = allowRegrade ? all.filter((s) => !s.skip).length : ready.length;
          if (!targetCnt) {
            toast('没有可提交的学生', 'err');
            return;
          }
          closeModal();
          try {
            const resp = await api('/api/batch_submit', {
              method: 'POST',
              body: JSON.stringify({
                zuoyeId: state.curHwId,
                confirm: true,
                confirmed: Object.fromEntries((allowRegrade ? all.filter(s=>!s.skip) : ready).map(s=>[s.zuoyesId,s.revision])),
                allow_regrade: allowRegrade,
                ignore_lock: ignoreLock,
              }),
            });
            const done = await pollTask(resp.taskId, allowRegrade ? '正在重新批量提交爱问云' : '正在批量提交爱问云');
            const r = done.result || {};
            const okCnt = (r.results || []).filter((x) => !x.skipped && x.verified === true).length;
            const errList = r.errors || [];
            openModal(
              errList.length ? '已暂停 · 剩余 ' + r.remaining + ' 人未尝试' : '批量提交完成',
              `<p>成功提交 <strong>${okCnt}</strong> 人，留师跳过 <strong>${(r.held || []).length}</strong> 人，异常 <strong>${errList.length}</strong> 人。</p>` +
              (r.results||[]).filter(x=>x.skipped).map(x=>'<p>'+esc(x.studentName)+' · '+esc(x.reason)+'</p>').join('') +
              (errList.length ? `<pre style="background:#fef2f2;padding:8px;border-radius:5px;white-space:pre-wrap">${esc(JSON.stringify(errList, null, 2))}</pre>` : ''),
              [{ text: '完成', cls: 'btn btn-primary', onClick: closeModal }],
            );
            state.hwDetail = await api(`/api/homework/${state.curHwId}`);
            renderStudentList();
            if (state.curStuKey) selectStudent(state.curStuKey);
          } catch (err) {
            closeModal();
            toast(`批量提交出错：${err.message}`, 'err');
          }
        },
      },
    ]);
    const regradeChk = $('#chk-batch-regrade');
    if (regradeChk) {
      regradeChk.onchange = () => {
        const box = $('#batch-target-preview');
        if (box) box.innerHTML = renderPreviewList(regradeChk.checked);
      };
    }
  }

  // ---------------- AI 引擎配置、本地答案库与一键自动批改 ----------------
  function formatActiveEngineBadge(cfg) {
    if (!cfg) return '--';
    const p = cfg.provider || 'agy_cli';
    const base = PROVIDER_LABELS[p] || p;
    const mod = (cfg[p] && cfg[p].model) || '';
    if (!mod) return base;
    const presets = (cfg.model_presets && cfg.model_presets[p]) || [];
    const hit = presets.find((x) => x.value === mod);
    const shortName = hit ? hit.label.split('（')[0].trim() : mod;
    return `${base} · ${shortName}`;
  }

  async function loadAiSettings(refresh = false) {
    try {
      const cfg = await api(`/api/ai/settings${refresh ? '?refresh=1' : ''}`);
      state.aiSettings = cfg;
      $('#ai-provider-label').textContent = formatActiveEngineBadge(cfg);
      return cfg;
    } catch (_) {
      return state.aiSettings;
    }
  }

  function renderAnswerStatusBar() {
    const bar = $('#cur-hw-answer-bar');
    if (!bar) return;
    const det = state.hwDetail;
    if (!det || !det.pulled) {
      bar.classList.add('hidden');
      return;
    }
    const ak = det.answer_key || {};
    const hasAns = Boolean((ak.answer_text || '').trim() || (ak.answer_images && ak.answer_images.length));
    bar.classList.remove('hidden', 'ok', 'suggest', 'empty');
    if (hasAns) {
      bar.classList.add('ok');
      const imgCnt = (ak.answer_images || []).length;
      const pgTxt = ak.pdf_pages_spec ? `第${ak.pdf_pages_spec}页` : (imgCnt ? `${imgCnt}张图` : '纯文字');
      const prefix = '标准答案';
      bar.innerHTML = `<span class="ans-status-text" title="${esc(ak.source_label || ak.source_pdf_name || '')}">${prefix}（${esc(pgTxt)}）</span><button type="button" class="btn-xs" id="btn-bar-ans">管理</button>`;
      $('#btn-bar-ans').onclick = () => openAnswerModal();
    } else if (ak.suggested_pdf) {
      bar.classList.add('suggest');
      const sp = ak.suggested_pdf;
      bar.innerHTML = `<span class="ans-status-text" title="${esc(sp.name)}">📄 本地已有《${esc(sp.topic || sp.name)}》PDF</span><button type="button" class="btn-xs" id="btn-bar-auto-extract">一键提取${esc(det.kind || '')}</button>`;
      $('#btn-bar-auto-extract').onclick = async () => {
        try {
          const resp = await api('/api/answers/apply', {
            method: 'POST',
            body: JSON.stringify({ zuoyeId: state.curHwId, pdf_id: sp.pdf_id, target_kind: det.kind || '' }),
          });
          state.hwDetail.answer_key = resp.answer_key;
          renderAnswerStatusBar();
          const info = resp.answer_key?.extract_info || {};
          toast(`已自动提取「${info.mode_label || det.kind}」（${info.question_count || '?'}题）并保存到本地`, 'ok');
        } catch (err) {
          toast(`自动提取失败：${err.message}`, 'err');
        }
      };
    } else {
      bar.classList.add('empty');
      bar.innerHTML = `<span class="ans-status-text">尚未保存本作业标准答案</span><button type="button" class="btn-xs" id="btn-bar-ans">导入PDF/录入</button>`;
      $('#btn-bar-ans').onclick = () => openAnswerModal();
    }
  }

  function renderModelPicker(idPrefix, presets, curVal) {
    const list = presets || [];
    const matched = list.some((p) => p.value === (curVal ?? ''));
    const selVal = matched ? (curVal ?? '') : '__custom__';
    const opts = list.map((p) => `<option value="${esc(p.value)}" ${selVal === p.value ? 'selected' : ''}>${esc(p.label)}</option>`).join('') +
      `<option value="__custom__" ${selVal === '__custom__' ? 'selected' : ''}>自定义输入模型名…</option>`;
    return `
      <select id="${idPrefix}-sel" class="select-compact" style="width:100%">${opts}</select>
      <input id="${idPrefix}-custom" class="input-sm ${selVal === '__custom__' ? '' : 'hidden'}" placeholder="手动输入模型 ID" value="${esc(curVal || '')}" style="margin-top:4px" />`;
  }

  function bindModelPicker(idPrefix) {
    const sel = $(`#${idPrefix}-sel`);
    const inp = $(`#${idPrefix}-custom`);
    if (!sel || !inp) return;
    sel.onchange = () => {
      const isCustom = sel.value === '__custom__';
      inp.classList.toggle('hidden', !isCustom);
      if (isCustom) inp.focus();
    };
  }

  function readModelPicker(idPrefix) {
    const sel = $(`#${idPrefix}-sel`);
    const inp = $(`#${idPrefix}-custom`);
    if (!sel) return '';
    return sel.value === '__custom__' ? (inp ? inp.value.trim() : '') : sel.value;
  }

  function openAiSettingsModal() {
    const cfg = state.aiSettings || { provider: 'agy_cli', concurrency: 2, agy_cli: {}, codex_cli: {}, gemini_api: {}, openai_api: {}, detected_clis: {}, model_presets: {} };
    const det = cfg.detected_clis || {};
    const agyReady = Boolean(det.agy || cfg.agy_cli?.cli_path);
    const codexReady = Boolean(det.codex || cfg.codex_cli?.cli_path);
    const pr = cfg.model_presets || {};
    const curProv = cfg.provider === 'gemini_cli' ? 'agy_cli' : (cfg.provider || 'agy_cli');
    const effort = cfg.codex_cli?.reasoning_effort || 'medium';
    const html = `
      <div style="display:flex;flex-direction:column;gap:10px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong>当前批改引擎</strong>
          <button type="button" id="btn-refresh-models" class="btn-xs">↻ 刷新本机模型列表</button>
        </div>
        <select id="ai-set-provider" class="select-compact">
          <option value="agy_cli" ${curProv === 'agy_cli' ? 'selected' : ''}>Antigravity 反重力引擎（Gemini Neon / Carbon / Helium / Claude 5.5 ${agyReady ? '· 已就绪' : '· 未安装'}）</option>
          <option value="codex_cli" ${curProv === 'codex_cli' ? 'selected' : ''}>Codex CLI（备选 · ${codexReady ? '已检测到' : '未检测到'}）</option>
          <option value="gemini_api" ${curProv === 'gemini_api' ? 'selected' : ''}>Gemini 原生 API（备选 · 自备 Key）</option>
          <option value="openai_api" ${curProv === 'openai_api' ? 'selected' : ''}>独立 OpenAI 兼容 API（备选 · 自备 Key）</option>
        </select>

        <div id="sec-agy_cli" class="ai-sec" style="display:flex;flex-direction:column;gap:6px;padding:10px;background:#f6f5f1;border-radius:6px">
          <div style="font-size:12px;color:#1e3a5f">
            直连本机 <strong>Antigravity（反重力）</strong>账号全部前沿模型，自动使用 <code>--json-schema</code> 严格结构化输出。
            ${agyReady ? `<span style="color:#15803d">✓ 已检测到本机 agy</span>` : '<br/><span style="color:#b45309">未检测到 agy：在 PowerShell 运行 <code>irm https://antigravity.google/cli/install.ps1 | iex</code> 安装后点上方刷新即可。</span>'}
          </div>
          <label style="font-size:12px">选择反重力好模型：${renderModelPicker('ai-agy-m', pr.agy_cli, cfg.agy_cli?.model ?? 'gemini-4-neon-high')}</label>
          <label style="font-size:12px">CLI 路径（留空自动探测）：<input id="ai-agy-path" class="input-sm" value="${esc(cfg.agy_cli?.cli_path || '')}" /></label>
        </div>

        <div id="sec-codex_cli" class="ai-sec" style="display:flex;flex-direction:column;gap:6px;padding:10px;background:#f6f5f1;border-radius:6px">
          <div style="font-size:12px;color:#555">备选引擎：调用本机 <code>codex exec</code></div>
          <label style="font-size:12px">选择模型：${renderModelPicker('ai-codex-m', pr.codex_cli, cfg.codex_cli?.model ?? '')}</label>
          <label style="font-size:12px">思考深度：
            <select id="ai-codex-effort" class="select-compact" style="width:100%">
              <option value="low" ${effort === 'low' ? 'selected' : ''}>low（快速省额度）</option>
              <option value="medium" ${effort === 'medium' ? 'selected' : ''}>medium（推荐·均衡）</option>
              <option value="high" ${effort === 'high' ? 'selected' : ''}>high（高精度）</option>
            </select>
          </label>
          <label style="font-size:12px">CLI 路径（留空自动探测）：<input id="ai-codex-path" class="input-sm" value="${esc(cfg.codex_cli?.cli_path || '')}" /></label>
        </div>

        <div id="sec-gemini_api" class="ai-sec" style="display:flex;flex-direction:column;gap:6px;padding:10px;background:#f6f5f1;border-radius:6px">
          <label style="font-size:12px">选择模型：${renderModelPicker('ai-gem-m', pr.gemini_api, cfg.gemini_api?.model ?? 'gemini-2.5-pro')}</label>
          <label style="font-size:12px">Base URL：<input id="ai-gem-url" class="input-sm" value="${esc(cfg.gemini_api?.base_url || 'https://generativelanguage.googleapis.com')}" /></label>
          <label style="font-size:12px">API Key（${cfg.gemini_api?.has_key ? '已保存：' + esc(cfg.gemini_api.api_key_masked) + '，留空保持不变' : '未配置'}）：<input id="ai-gem-key" type="password" class="input-sm" placeholder="输入 Gemini API Key（仅存本机）" /></label>
        </div>

        <div id="sec-openai_api" class="ai-sec" style="display:flex;flex-direction:column;gap:6px;padding:10px;background:#f6f5f1;border-radius:6px">
          <label style="font-size:12px">选择模型：${renderModelPicker('ai-oai-m', pr.openai_api, cfg.openai_api?.model ?? 'gpt-4o')}</label>
          <label style="font-size:12px">Base URL（兼容 /v1）：<input id="ai-oai-url" class="input-sm" value="${esc(cfg.openai_api?.base_url || 'https://api.openai.com/v1')}" /></label>
          <label style="font-size:12px">API Key（${cfg.openai_api?.has_key ? '已保存：' + esc(cfg.openai_api.api_key_masked) + '，留空保持不变' : '未配置'}）：<input id="ai-oai-key" type="password" class="input-sm" placeholder="sk-...（仅存本机）" /></label>
        </div>

        <div style="display:flex;gap:12px;align-items:center;font-size:12px">
          <label>并发批改人数：<input id="ai-concurrency" type="number" min="1" max="4" class="input-num" value="${cfg.concurrency || 2}" /></label>
          <span style="color:#848894">配置仅存于本机 .grading_work/ai_settings.json</span>
        </div>
        <div id="ai-test-out" style="font-size:12px;color:#15803d"></div>
      </div>`;

    const collectForm = () => ({
      provider: $('#ai-set-provider').value,
      concurrency: Math.max(1, Math.min(4, Number($('#ai-concurrency').value || 2))),
      agy_cli: {
        cli_path: $('#ai-agy-path').value.trim(),
        model: readModelPicker('ai-agy-m'),
      },
      codex_cli: {
        cli_path: $('#ai-codex-path').value.trim(),
        model: readModelPicker('ai-codex-m'),
        reasoning_effort: $('#ai-codex-effort').value,
      },
      gemini_api: {
        base_url: $('#ai-gem-url').value.trim(),
        api_key: $('#ai-gem-key').value.trim(),
        model: readModelPicker('ai-gem-m'),
      },
      openai_api: {
        base_url: $('#ai-oai-url').value.trim(),
        api_key: $('#ai-oai-key').value.trim(),
        model: readModelPicker('ai-oai-m'),
      },
    });

    openModal('AI 批改引擎设置', html, [
      { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
      {
        text: '测试连接',
        cls: 'btn btn-secondary',
        onClick: async () => {
          const out = $('#ai-test-out');
          out.style.color = '#555';
          out.textContent = '正在测试连接与模型可用性…';
          try {
            const res = await api('/api/ai/test', { method: 'POST', body: JSON.stringify(collectForm()) });
            out.style.color = '#15803d';
            out.textContent = `✓ ${res.detail}（${res.elapsed_s}s）`;
          } catch (err) {
            out.style.color = '#dc2626';
            out.textContent = `✗ ${err.message}`;
          }
        },
      },
      {
        text: '保存设置',
        cls: 'btn btn-primary',
        onClick: async () => {
          try {
            const saved = await api('/api/ai/settings', { method: 'POST', body: JSON.stringify(collectForm()) });
            state.aiSettings = saved;
            $('#ai-provider-label').textContent = formatActiveEngineBadge(saved);
            closeModal();
            toast('AI 引擎配置已保存', 'ok');
          } catch (err) {
            toast(`保存失败：${err.message}`, 'err');
          }
        },
      },
    ]);

    ['ai-agy-m', 'ai-codex-m', 'ai-gem-m', 'ai-oai-m'].forEach(bindModelPicker);
    const syncVis = () => {
      const p = $('#ai-set-provider').value;
      $$('.ai-sec').forEach((el) => { el.style.display = el.id === `sec-${p}` ? 'flex' : 'none'; });
    };
    $('#ai-set-provider').onchange = syncVis;
    syncVis();

    const refBtn = $('#btn-refresh-models');
    if (refBtn) {
      refBtn.onclick = async () => {
        refBtn.disabled = true;
        refBtn.textContent = '正在扫描…';
        await loadAiSettings(true);
        openAiSettingsModal();
        toast('已重新扫描反重力最新模型列表', 'ok');
      };
    }
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve({ name: file.name, data_base64: String(fr.result || '') });
      fr.onerror = () => reject(new Error(`读取文件失败：${file.name}`));
      fr.readAsDataURL(file);
    });
  }

  // 构建可复用的「智能答案编辑 + PDF 自动提取 + 本地答案库」面板
  function buildAnswerEditorHtml(ak, det, libData) {
    const pdfs = (libData && libData.pdfs) || [];
    const keys = (libData && libData.keys) || [];
    const thumbs = (ak.answer_image_urls || []).map((u, idx) => `<img src="${esc(u)}" alt="答案图${idx + 1}" title="点击新窗口查看大图" onclick="window.open('${esc(u)}','_blank')" />`).join('');
    const pdfOpts = pdfs.map((p) => `<option value="${esc(p.pdf_id)}" ${p.pdf_id === ak.source_pdf_id ? 'selected' : ''}>${esc(p.topic ? `[${p.topic}] ` : '')}${esc(p.name)}（${p.total_pages}页）</option>`).join('');
    const keyOpts = keys.map((k) => `<option value="${esc(k.key_id)}">${esc(k.title)}（${esc(k.kind || '')}${k.pdf_pages_spec ? ' · 第' + k.pdf_pages_spec + '页' : ''}）</option>`).join('');

    return `
      <div style="display:flex;flex-direction:column;gap:8px">
        ${ak.source === 'library_auto' ? `<div style="padding:6px 9px;background:#ecfdf3;border:1px solid #bbf7d0;border-radius:6px;font-size:12px;color:#15803d">✨ ${esc(ak.source_label || '已自动匹配本地答案库')}</div>` : ''}

        <!-- 上传答案 PDF / 图片自动提取区 -->
        <div class="pdf-extract-box" id="pdf-extract-box">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <strong>上传答案 PDF（自动识别「${esc(det.kind || '课前预习/课后巩固')}」并提取对应答案）</strong>
            <span style="color:#64748b">传过一次即自动存入本地答案库</span>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <input type="file" id="run-ans-files" accept=".pdf,image/*" multiple style="flex:1;min-width:180px" />
            ${pdfs.length ? `
              <select id="run-lib-pdf-sel" class="select-sm" style="max-width:230px">
                <option value="">或从本地已传 PDF 直接提取…</option>
                ${pdfOpts}
              </select>` : ''}
          </div>
          <div id="pdf-extract-status" class="hidden" style="display:flex;flex-direction:column;gap:6px"></div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <label style="flex:1;min-width:160px">提取/附带 PDF 页码（自动填充，可微调如 <code>6-7</code>）：
              <input id="run-pdf-pages" class="input-sm" placeholder="上传 PDF 自动识别，留空取全卷" value="${esc(ak.pdf_pages_spec || '')}" />
            </label>
            ${keys.length ? `
              <label style="flex:1;min-width:180px">套用本地已存答案：
                <select id="run-lib-key-sel" class="select-sm" style="width:100%">
                  <option value="">选择已有答案套用…</option>
                  ${keyOpts}
                </select>
              </label>` : ''}
          </div>
          <input type="hidden" id="run-src-pdf-id" value="${esc(ak.source_pdf_id || '')}" />
          <input type="hidden" id="run-src-pdf-name" value="${esc(ak.source_pdf_name || '')}" />
          ${thumbs ? `<div><div style="color:#15803d;font-size:11px">✓ 已缓存 ${ak.answer_image_urls.length} 张答案参考图（点击可放大）：</div><div class="ans-thumbs">${thumbs}</div></div>` : ''}
        </div>

        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>标准答案与题目范围</strong>
            <label class="chk-inline"><input type="checkbox" id="run-save-lib" checked /> 同步存入全局答案库（其他班可手动选择）</label>
          </div>
          <button type="button" class="btn-xs" id="structure">用当前默认引擎整理题单 · 1 次调用</button>
          <small>精准题单每行一题，用竖线分隔。如 1|选择|B 或 2(1)|多空|1,2,3,4。支持数值、多解、有序、代数、证明、解答和作图。普通答案需人工核对范围。</small>
          <textarea id="run-ans-text" class="comment-area" rows="7" placeholder="上传答案 PDF 将自动提取对应板块题目与【解答】；也可直接粘贴文字答案，例：只改课后巩固 1~5 题：1.B  2.D ...">${esc(ak.answer_text || '')}</textarea>
        </label>
      </div>`;
  }

  function bindAnswerEditorEvents(det) {
    const structure = $('#structure');
    structure.onclick = async e => {
      e.preventDefault();
      if ($('#run-ans-files')?.files?.length && !$('#run-ans-text').value.trim())
        return toast('请先保存新上传的答案图片，再打开答案整理题单','err');
      structure.disabled = true;
      const input = $('#run-ans-text');
      try {
        const result = await api('/api/answers/structure',{method:'POST',body:JSON.stringify({
          zuoyeId:state.curHwId,text:input.value})});
        if (confirm('请核对题单，确认后填入编辑框，保存后生效。\n\n'+result.text)) {
          input.value=result.text;
          if ($('#answer-ok')) $('#answer-ok').checked=false;
        }
      } catch(e){toast(e.message,'err');}
      finally {structure.disabled=false;}
    };
    $('#run-ans-text').oninput=()=>{if($('#answer-ok')) $('#answer-ok').checked=false;};
    const statusBox = $('#pdf-extract-status');
    const wrapBox = $('#pdf-extract-box');

    const renderExtractResult = (res) => {
      if (!statusBox) return;
      statusBox.classList.remove('hidden');
      if (wrapBox) wrapBox.classList.toggle('warn', Boolean(res.topic_warning));

      const modesHtml = (res.available_modes || []).map((m) =>
        `<button type="button" class="mode-chip ${m.kind === res.target_kind ? 'active' : ''}" data-kind="${esc(m.kind)}">${esc(m.label)}</button>`
      ).join('');

      const qHtml = (res.questions || []).map((q) =>
        `<span class="q-preview-pill" title="${esc(q.preview)}">第${esc(q.qid)}题${q.short_answer ? '：' + esc(q.short_answer.slice(0, 18)) : ''}</span>`
      ).join('');

      statusBox.innerHTML = `
        <div style="color:${res.topic_warning ? '#b45309' : '#15803d'};font-weight:600">
          ${res.topic_warning ? '⚠️ ' + esc(res.topic_warning) + '<br/>' : ''}
          ✓ 已自动提取「${esc(res.mode_label)}」：共 ${res.question_count} 题，页码 ${esc(res.pdf_pages_spec || '全部')}（已入本地答案 PDF 库）
        </div>
        <div class="mode-chips">${modesHtml}</div>
        ${qHtml ? `<div class="q-preview-list">${qHtml}</div>` : ''}
      `;

      $('#run-ans-text').value = res.answer_text || '';
      $('#run-pdf-pages').value = res.pdf_pages_spec || '';
      if (res.pdf_id) $('#run-src-pdf-id').value = res.pdf_id;
      if (res.pdf_name) $('#run-src-pdf-name').value = res.pdf_name;

      statusBox.querySelectorAll('.mode-chip').forEach((btn) => {
        btn.onclick = async () => {
          const pdfId = $('#run-src-pdf-id').value;
          if (!pdfId) return;
          btn.disabled = true;
          try {
            const r2 = await api('/api/answers/parse_pdf', {
              method: 'POST',
              body: JSON.stringify({ zuoyeId: state.curHwId, pdf_id: pdfId, target_kind: btn.dataset.kind }),
            });
            renderExtractResult(r2);
            toast(`已切换提取板块：${r2.mode_label}`, 'ok');
          } catch (err) {
            toast(`切换板块失败：${err.message}`, 'err');
          }
        };
      });
    };

    const fileInput = $('#run-ans-files');
    if (fileInput) {
      fileInput.onchange = async () => {
        const fl = Array.from(fileInput.files || []);
        const pdfFile = fl.find((f) => f.name.toLowerCase().endsWith('.pdf'));
        if (!pdfFile) return;
        statusBox.classList.remove('hidden');
        statusBox.innerHTML = '<div style="color:#1e3a5f">⏳ 正在零 Token 解析答案 PDF 并自动识别对应板块…</div>';
        try {
          const encoded = await readFileAsBase64(pdfFile);
          const res = await api('/api/answers/parse_pdf', {
            method: 'POST',
            body: JSON.stringify({
              zuoyeId: state.curHwId,
              title: det.title || '',
              pdf_name: encoded.name,
              data_base64: encoded.data_base64,
              target_kind: det.kind || '',
              save_pdf_to_library: true,
            }),
          });
          renderExtractResult(res);
          toast(`已自动提取「${res.mode_label}」（${res.question_count} 题）`, 'ok');
        } catch (err) {
          statusBox.innerHTML = `<div style="color:#dc2626">✗ PDF 自动解析失败：${esc(err.message)}</div>`;
        }
      };
    }

    const pdfSel = $('#run-lib-pdf-sel');
    if (pdfSel) {
      pdfSel.onchange = async () => {
        const pdfId = pdfSel.value;
        if (!pdfId) return;
        statusBox.classList.remove('hidden');
        statusBox.innerHTML = '<div style="color:#1e3a5f">⏳ 正在从本地 PDF 自动提取对应板块答案…</div>';
        try {
          const res = await api('/api/answers/parse_pdf', {
            method: 'POST',
            body: JSON.stringify({
              zuoyeId: state.curHwId,
              title: det.title || '',
              pdf_id: pdfId,
              target_kind: det.kind || '',
            }),
          });
          renderExtractResult(res);
          toast(`已从本地 PDF 自动提取「${res.mode_label}」`, 'ok');
        } catch (err) {
          statusBox.innerHTML = `<div style="color:#dc2626">✗ 提取失败：${esc(err.message)}</div>`;
        }
      };
    }

    const keySel = $('#run-lib-key-sel');
    if (keySel) {
      keySel.onchange = async () => {
        const kid = keySel.value;
        if (!kid) return;
        try {
          const resp = await api('/api/answers/apply', {
            method: 'POST',
            body: JSON.stringify({ zuoyeId: state.curHwId, key_id: kid }),
          });
          const ak = resp.answer_key || {};
          state.hwDetail.answer_key = ak;
          $('#run-ans-text').value = ak.answer_text || '';
          $('#run-pdf-pages').value = ak.pdf_pages_spec || '';
          $('#run-src-pdf-id').value = ak.source_pdf_id || '';
          $('#run-src-pdf-name').value = ak.source_pdf_name || '';
          renderAnswerStatusBar();
          toast(`已套用本地答案：${ak.title || kid}`, 'ok');
        } catch (err) {
          toast(`套用失败：${err.message}`, 'err');
        }
      };
    }
  }

  async function collectAnswerPayload() {
    const filesEl = $('#run-ans-files');
    const srcPdfId = ($('#run-src-pdf-id')?.value || '').trim();
    const srcPdfName = ($('#run-src-pdf-name')?.value || '').trim();
    const files = [];
    if (filesEl && filesEl.files && filesEl.files.length) {
      for (const f of filesEl.files) {
        // 若 PDF 已通过 parse_pdf 存入本地库，无需重复上传大体积 base64，直接用 source_pdf_id 按页渲染
        if (f.name.toLowerCase().endsWith('.pdf') && srcPdfId) continue;
        files.push(await readFileAsBase64(f));
      }
    }
    return {
      answer_text: ($('#run-ans-text')?.value || '').trim(),
      answer_files: files,
      pdf_pages: ($('#run-pdf-pages')?.value || '').trim(),
      source_pdf_id: srcPdfId,
      source_pdf_name: srcPdfName,
      custom_instructions: ($('#run-ai-note')?.value || '').trim(),
      save_to_library: Boolean($('#run-save-lib')?.checked ?? true),
    };
  }

  async function openAnswerModal() {
    if (!state.curHwId || !state.hwDetail) return;
    const det = state.hwDetail;
    const libData = await api(`/api/answers/library?zuoyeId=${encodeURIComponent(state.curHwId)}`).catch(() => ({ keys: [], pdfs: [] }));
    const ak = {...det.answer_key, ...(libData.current || {})};
    const html = buildAnswerEditorHtml(ak, det, libData);

    openModal(`标准答案管理：${det.title}`, html, [
      {
        text: '清空本作业答案',
        cls: 'btn btn-ghost-danger',
        onClick: async () => {
          if (!confirm('仅清空当前作业框的本地答案（不删全局答案库）？')) return;
          await api('/api/answers/delete', { method: 'POST', body: JSON.stringify({ item_type: 'homework', zuoyeId: state.curHwId }) });
          state.hwDetail = await api(`/api/homework/${state.curHwId}`);
          renderAnswerStatusBar();
          closeModal();
          toast('已清空本作业框答案', 'ok');
        },
      },
      { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
      {
        text: '保存到本地',
        cls: 'btn btn-primary',
        onClick: async () => {
          try {
            const ap = await collectAnswerPayload();
            if (!ap.answer_text && !ap.answer_files.length && !ap.source_pdf_id && !(ak.answer_images || []).length) {
              toast('请先上传答案 PDF/图片，或输入文字答案', 'err');
              return;
            }
            const resp = await api('/api/answers/save', {
              method: 'POST',
              body: JSON.stringify({ zuoyeId: state.curHwId, title: det.title || '', ...ap }),
            });
            state.hwDetail = await api('/api/homework/' + state.curHwId);
            renderAnswerStatusBar();
            renderStudentList();
            if(state.curStuKey)selectStudent(state.curStuKey);
            closeModal();
            toast('标准答案已保存到本地（其他班级可选择复用）', 'ok');
          } catch (err) {
            toast(`保存答案失败：${err.message}`, 'err');
          }
        },
      },
    ]);
    bindAnswerEditorEvents(det);
  }

  async function openGlobalAnswerLibraryModal() {
    const lib = await api('/api/answers/library').catch(() => ({ keys: [], pdfs: [] }));
    const keysHtml = (lib.keys || []).length
      ? lib.keys.map((k) => `
          <div class="lib-item">
            <div class="lib-item-main">
              <div class="lib-item-title">${esc(k.title)}</div>
              <div class="lib-item-sub">${esc(k.topic || '未识别专题')} · ${esc(k.kind || '')}${k.pdf_pages_spec ? ` · 第${esc(k.pdf_pages_spec)}页` : ''} · ${k.image_count || 0}张图</div>
            </div>
            <div style="display:flex;gap:4px">
              ${state.curHwId ? `<button type="button" class="btn-xs" data-apply-key="${esc(k.key_id)}">套用到当前作业</button>` : ''}
              <button type="button" class="btn-xs" style="color:#dc2626" data-del-key="${esc(k.key_id)}">删除</button>
            </div>
          </div>`).join('')
      : '<div style="color:#848894;font-size:12px;padding:6px">暂未保存文字/结构化答案。在任意作业框保存答案后会自动沉淀到这里。</div>';

    const pdfsHtml = (lib.pdfs || []).length
      ? lib.pdfs.map((p) => `
          <div class="lib-item">
            <div class="lib-item-main">
              <div class="lib-item-title">${esc(p.name)}</div>
              <div class="lib-item-sub">${esc(p.topic || '未识别专题')} · 共 ${p.total_pages} 页 · ${p.size_kb} KB</div>
            </div>
            <div style="display:flex;gap:4px">
              ${state.curHwId ? `<button type="button" class="btn-xs" data-apply-pdf="${esc(p.pdf_id)}">提取到当前作业</button>` : ''}
              <button type="button" class="btn-xs" style="color:#dc2626" data-del-pdf="${esc(p.pdf_id)}">删除</button>
            </div>
          </div>`).join('')
      : '<div style="color:#848894;font-size:12px;padding:6px">暂未导入答案 PDF。可在下方直接批量导入讲义答案 PDF，以后打开对应专题的「课前预习」或「课后巩固」都会自动匹配提取！</div>';

    const html = `
      <div style="display:flex;flex-direction:column;gap:12px">
        <div class="pdf-extract-box">
          <strong>📥 导入讲义答案 PDF 到本地库（支持一次选多个专题 PDF）</strong>
          <input type="file" id="lib-upload-pdfs" accept=".pdf" multiple />
          <div id="lib-upload-msg" style="font-size:12px;color:#15803d"></div>
        </div>
        <div>
          <strong style="display:block;margin-bottom:6px">已存答案 PDF（${(lib.pdfs || []).length} 份）</strong>
          <div class="lib-list">${pdfsHtml}</div>
        </div>
        <div>
          <strong style="display:block;margin-bottom:6px">已存作业框答案（${(lib.keys || []).length} 条，跨班级自动复用）</strong>
          <div class="lib-list">${keysHtml}</div>
        </div>
      </div>`;

    openModal('本地答案库（永久保存 · 清理缓存不删除）', html, [
      { text: '关闭', cls: 'btn btn-primary', onClick: closeModal },
    ]);

    const up = $('#lib-upload-pdfs');
    if (up) {
      up.onchange = async () => {
        const fl = Array.from(up.files || []);
        if (!fl.length) return;
        const msg = $('#lib-upload-msg');
        msg.style.color = '#1e3a5f';
        msg.textContent = `正在导入 ${fl.length} 份 PDF…`;
        let okCnt = 0;
        for (const f of fl) {
          try {
            const enc = await readFileAsBase64(f);
            await api('/api/answers/parse_pdf', {
              method: 'POST',
              body: JSON.stringify({ pdf_name: enc.name, data_base64: enc.data_base64, save_pdf_to_library: true }),
            });
            okCnt++;
          } catch (err) {
            toast(`${f.name} 导入失败：${err.message}`, 'err');
          }
        }
        toast(`已导入 ${okCnt} 份答案 PDF 到本地库`, 'ok');
        openGlobalAnswerLibraryModal();
      };
    }

    $$('[data-del-key]').forEach((b) => {
      b.onclick = async () => {
        await api('/api/answers/delete', { method: 'POST', body: JSON.stringify({ item_type: 'key', item_id: b.dataset.delKey }) });
        openGlobalAnswerLibraryModal();
      };
    });
    $$('[data-del-pdf]').forEach((b) => {
      b.onclick = async () => {
        await api('/api/answers/delete', { method: 'POST', body: JSON.stringify({ item_type: 'pdf', item_id: b.dataset.delPdf }) });
        openGlobalAnswerLibraryModal();
      };
    });
    $$('[data-apply-key]').forEach((b) => {
      b.onclick = async () => {
        const resp = await api('/api/answers/apply', { method: 'POST', body: JSON.stringify({ zuoyeId: state.curHwId, key_id: b.dataset.applyKey }) });
        state.hwDetail.answer_key = resp.answer_key;
        renderAnswerStatusBar();
        closeModal();
        toast('已套用到当前作业框', 'ok');
      };
    });
    $$('[data-apply-pdf]').forEach((b) => {
      b.onclick = async () => {
        const resp = await api('/api/answers/apply', { method: 'POST', body: JSON.stringify({ zuoyeId: state.curHwId, pdf_id: b.dataset.applyPdf, target_kind: state.hwDetail?.kind || '' }) });
        state.hwDetail.answer_key = resp.answer_key;
        renderAnswerStatusBar();
        closeModal();
        toast(`已自动提取「${resp.answer_key?.extract_info?.mode_label || ''}」并保存到当前作业`, 'ok');
      };
    });
  }

  async function openAiGradeModal(singleStudent = null) {
    if(state.dirty)return toast('请先保存草稿','err');
    if (!state.curHwId || !state.hwDetail) return;
    const det = state.hwDetail;
    const libData = await api(`/api/answers/library?zuoyeId=${encodeURIComponent(state.curHwId)}`).catch(() => ({ keys: [], pdfs: [] }));
    const ak = {...det.answer_key, ...(libData.current || {})};
    const cfg = state.aiSettings || { provider: 'agy_cli', model_presets: {} };
    const curProv = cfg.provider === 'gemini_cli' ? 'agy_cli' : (cfg.provider || 'agy_cli');
    const allStus = det.students || [];
    const unplannedCnt = allStus.filter((s) => !s.has_plan).length;
    const defaultRegradeAll = !singleStudent && unplannedCnt === 0 && allStus.length > 0;
    const title = singleStudent ? `重批 · ${displayName(singleStudent)}` : `批改 · ${det.title}`;

    const hasKey = Boolean(ak.answer_text?.trim() || ak.answer_images?.length);
    const keyLabel = hasKey ? [ak.source_pdf_name,ak.pdf_pages_spec?'第 '+ak.pdf_pages_spec+' 页':'',ak.answer_images?.length?ak.answer_images.length+' 张图':'文字答案'].filter(Boolean).join(' · ') : '请先添加答案';
    const html = `
      <div class="grade-options">
        <div style="display:grid;grid-template-columns:1fr 1.5fr;gap:8px">
          <label style="display:flex;flex-direction:column;gap:3px;font-size:12px">
            <strong>批改引擎</strong>
            <select id="run-ai-provider" class="select-compact">
              <option value="agy_cli" ${curProv === 'agy_cli' ? 'selected' : ''}>Antigravity</option>
              <option value="codex_cli" ${curProv === 'codex_cli' ? 'selected' : ''}>Codex CLI</option>
              <option value="gemini_api" ${curProv === 'gemini_api' ? 'selected' : ''}>Gemini 原生 API</option>
              <option value="openai_api" ${curProv === 'openai_api' ? 'selected' : ''}>独立 OpenAI 兼容 API</option>
            </select>
          </label>
          <label style="display:flex;flex-direction:column;gap:3px;font-size:12px">
            <strong>主判模型</strong>
            <select id="run-ai-model" class="select-compact"></select>
          </label>
        </div>

        ${singleStudent ? '' : `
        <div class="scope">
          <strong>批改范围</strong>
          <label class="chk-inline">
            <input type="radio" name="run-scope" value="unplanned" ${!defaultRegradeAll ? 'checked' : ''} />
            <span>只批待批学生 · ${unplannedCnt} 人</span>
          </label>
          <label class="chk-inline">
            <input type="radio" name="run-scope" value="all" ${defaultRegradeAll ? 'checked' : ''} />
            <span><strong style="color:#b45309">重批全班 · ${allStus.length} 人，覆盖旧草稿</strong></span>
          </label>
        </div>`}

        <details id="key-editor" ${hasKey?'':'open'}>
          <summary>标准答案 <span>${esc(keyLabel)}</span></summary>
          ${buildAnswerEditorHtml(ak, det, libData)}
        </details>
        <div class="usage">
          <label><input id="accelerate" type="checkbox" checked> 智能加速</label>
          <label><input id="blind" type="checkbox" checked> 独立读图</label>
          <div id="estimate"></div>
        </div>
        <details ${ak.custom_instructions?'open':''}><summary>补充批改要求 <span>选填</span></summary>
          <textarea id="run-ai-note" class="comment-area" rows="2" aria-label="补充批改要求" placeholder="例如，证明题重点检查每一步的依据">${esc(ak.custom_instructions || '')}</textarea>
        </details>
        <label class="key-check"><input id="answer-ok" type="checkbox"> 已核对讲义版本、标准答案和题目范围</label>
      </div>`;

    openModal(title, html, [
      { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
      {
        text: '保存答案',
        cls: 'btn btn-secondary',
        onClick: async () => {
          try {
            const ap = await collectAnswerPayload();
            const resp = await api('/api/answers/save', {
              method: 'POST',
              body: JSON.stringify({ zuoyeId: state.curHwId, title: det.title || '', ...ap }),
            });
            state.hwDetail = await api('/api/homework/' + state.curHwId);
            renderAnswerStatusBar();
            renderStudentList();
            if(state.curStuKey)selectStudent(state.curStuKey);
            toast('标准答案已保存到本地', 'ok');
          } catch (err) {
            toast(`保存答案失败：${err.message}`, 'err');
          }
        },
      },
      {
        text: singleStudent ? '开始重批此人' : (defaultRegradeAll ? '开始整班重批' : '开始 AI 批改'),
        cls: 'btn btn-primary',
        onClick: async () => {
          try {
            const ap = await collectAnswerPayload();
            if (!$('#answer-ok').checked) return toast('请先核对答案和题号范围','err');
            const scopeEl = document.querySelector('input[name="run-scope"]:checked');
            const onlyUnplanned = singleStudent ? false : (scopeEl ? scopeEl.value === 'unplanned' : true);
            if(!onlyUnplanned && !singleStudent && allStus.some(s=>s.has_draft) && !confirm('重批会替换已有草稿和手动修正，确认继续？'))return;
            const payload = {
              zuoyeId: state.curHwId,
              provider: $('#run-ai-provider').value,
              model: $('#run-ai-model').value,
              ...ap,
              accelerate: $('#accelerate').checked, answer_confirmed: true, blind_read: $('#blind').checked, only_unplanned: onlyUnplanned,
              student_ids: singleStudent ? [singleStudent.studentId] : [],
            };
            closeModal();
            await beginGrade(payload);
          } catch (err) {
            closeModal();
            toast(`AI 批改出错：${err.message}`, 'err');
          }
        },
      },
    ]);

    const fillRunModels = () => {
      const p = $('#run-ai-provider').value;
      const presets = (cfg.model_presets && cfg.model_presets[p]) || [];
      const savedMod = (cfg[p] && cfg[p].model) ?? '';
      const sel = $('#run-ai-model');
      sel.innerHTML = presets.map((m) => `<option value="${esc(m.value)}" ${m.value === savedMod ? 'selected' : ''}>${esc(m.label)}</option>`).join('');
      if (savedMod && !presets.some((m) => m.value === savedMod)) {
        sel.innerHTML += `<option value="${esc(savedMod)}" selected>${esc(savedMod)}（已保存自定义）</option>`;
      }
    };
    function estimate() {
      const n = singleStudent ? 1 : $('input[name="run-scope"]:checked')?.value === 'all' ? allStus.length : unplannedCnt;
      const base = $('#blind').checked ? 2 : 1;
      $('#estimate').textContent = n + ' 份预计调用 ' + n*base + '–' + n*(base+1) + ' 次，存疑题合并高清复判。';
      if($('#accelerate').checked){
        if(n===1 && base===2 && (cfg.concurrency||2)>=2)$('#estimate').textContent+=' 读图和判分并行。';
        if($('#run-ai-provider').value==='agy_cli' && $('#run-ai-model').value.startsWith('gemini-4-neon-'))$('#estimate').textContent+=' 转录和可验算的简单题优先轻量模型，复判使用主模型。';
      }
      if($('#run-ai-provider').value==='codex_cli'){
        const limits={'gpt-6.2-sol':[17,180],'gpt-6.1-terra':[35,285],'gpt-6.3-astra':[18,150],'gpt-6-luna':[350,3000]}[$('#run-ai-model').value];
        if(limits)$('#estimate').textContent+=' Plus 标准速度按每份 '+(base+1)+' 次粗算，约 '+Math.floor(limits[0]/(base+1))+'–'+Math.floor(limits[1]/(base+1))+' 份 / 5 小时。图片复杂度和周限额会影响实际数量。';
      }
    }
    $('#blind').onchange = estimate;
    $('#accelerate').onchange = estimate;
    $('#key-editor').addEventListener('change',()=>{$('#answer-ok').checked=false;});
    $$('input[name="run-scope"]').forEach(el=>el.onchange=estimate);
    $('#run-ai-provider').onchange = ()=>{fillRunModels();estimate();};
    $('#run-ai-model').onchange=estimate;
    fillRunModels();
    estimate();
    bindAnswerEditorEvents(det);
  }

  // ---------------- 缓存管理弹窗 ----------------
  async function openCacheModal() {
    const data = await api('/api/cache');
    const rows = (data.entries || []).map((e) => `
      <tr>
        <td style="padding:4px 6px;border-bottom:1px solid #eee">${esc(e.title)}</td>
        <td style="padding:4px 6px;border-bottom:1px solid #eee">${e.is_protected ? '永久保护' : (e.is_standard_zuoye ? (e.all_submitted ? '已全交' : '进行中') : '临时测试')}</td>
        <td style="padding:4px 6px;border-bottom:1px solid #eee;text-align:right">${e.mb} MB</td>
      </tr>`).join('');
    openModal(
      `本地作业缓存（共 ${data.total_mb} MB）`,
      `<p>所有学生作业照片与草稿均仅存于本机 <code>.grading_work/</code> 目录，绝不上传第三方。</p>
       <table style="width:100%;border-collapse:collapse;font-size:12px">
         <thead><tr><th style="text-align:left;padding:4px 6px">目录</th><th style="text-align:left;padding:4px 6px">状态</th><th style="text-align:right;padding:4px 6px">大小</th></tr></thead>
         <tbody>${rows || '<tr><td colspan="3" style="padding:10px;text-align:center;color:#888">暂无缓存</td></tr>'}</tbody>
       </table>`,
      [
        { text: '关闭', cls: 'btn btn-secondary', onClick: closeModal },
        {
          text: '清理14天前旧缓存',
          cls: 'btn btn-secondary',
          onClick: async () => {
            const res = await api('/api/cleanup', { method: 'POST', body: JSON.stringify({ mode: 'older_than', keep_days: 14 }) });
            closeModal();
            loadCacheBadge();
            toast(`已释放 ${res.freed_mb} MB`, 'ok');
          },
        },
        {
          text: '清理测试与已批完缓存',
          cls: 'btn btn-primary',
          onClick: async () => {
            const res = await api('/api/cleanup', { method: 'POST', body: JSON.stringify({ mode: 'temp_and_done' }) });
            closeModal();
            loadCacheBadge();
            toast(`已清理 ${res.removed.length} 项，释放 ${res.freed_mb} MB`, 'ok');
          },
        },
      ],
    );
  }

  // ---------------- 事件绑定 ----------------
  function bindEvents() {
    document.addEventListener('click',e=>{
      if(!e.target.closest('.more summary'))$('.more').open=false;
    });
    document.addEventListener('keydown',e=>{if(e.key==='Escape')$('.more').open=false;});
    $('#modal-close').onclick = closeModal;
    $('#filter-group').onchange = (e) => { state.filterGroup = e.target.value; renderHomeworkList(); };
    $$('.topbar-center .seg-btn').forEach((b) => {
      b.onclick = () => {
        $$('.topbar-center .seg-btn').forEach((x) => x.classList.remove('active'));
        b.classList.add('active');
        state.filterKind = b.dataset.kind;
        renderHomeworkList();
      };
    });
    $('#chk-show-all').onchange = (e) => { state.showAll = e.target.checked; loadHomeworks(); };
    $('#btn-answer-lib').onclick = openGlobalAnswerLibraryModal;
    $('#btn-ai-settings').onclick = openAiSettingsModal;
    $('#btn-manage-answer').onclick = ()=>state.dirty?toast('请先保存草稿','err'):openAnswerModal();
    $('#btn-ai-grade-all').onclick = () => openAiGradeModal(null);
    $('#btn-ai-regrade-one').onclick = () => {
      if (state.curStuEdit) openAiGradeModal(state.curStuEdit);
    };
    $('#btn-sync').onclick = async()=>{
      if(state.dirty)return toast('请先保存草稿','err');
      await loadHomeworks();
      if(state.curHwId) await openHomework(state.curHwId,false);
    };
    $('#btn-cache').onclick = openCacheModal;
    $('#btn-shutdown').onclick = () => {
      if(watching)return toast('请先取消批改或等待完成','err');
      openModal('退出本地服务', '<p>确定关闭「改作业」后台服务？关闭后可随时再次双击桌面「改作业.exe」打开。</p>', [
        { text: '取消', cls: 'btn btn-secondary', onClick: closeModal },
        {
          text: '确认退出',
          cls: 'btn btn-danger',
          onClick: async () => {
            closeModal();
            await api('/api/shutdown', { method: 'POST', body: '{}' }).catch(() => {});
            document.body.innerHTML = '<div style="margin:20vh auto;text-align:center;font-family:sans-serif;color:#555"><h2>「改作业」服务已安全关闭</h2><p>可以直接关闭此浏览器标签页。</p></div>';
          },
        },
      ]);
    };

    $('#btn-back-hw').onclick = () => {
      if (state.dirty && !confirm('当前学生有未保存修改，确定返回作业框列表吗？')) return;
      state.dirty = false;
      state.curHwId = null;
      state.hwDetail = null;
      $('#pane-stu-list').classList.add('hidden');
      $('.app-shell').classList.add('home');
      $('#pane-hw-list').classList.remove('hidden');
      clearStudentView();
      loadHomeworks();
    };
    $('#btn-repull').onclick = async () => {
      if (!state.curHwId) return;
      try {
        await triggerPull(state.curHwId);
        await openHomework(state.curHwId, false);
      } catch (err) {
        closeModal();
        toast(`拉取失败：${err.message}`, 'err');
      }
    };
    const copyBtn = $('#btn-copy-prompt');
    if (copyBtn) {
      copyBtn.onclick = async () => {
        if (!state.hwDetail?.ai_prompt) return;
        try {
          await navigator.clipboard.writeText(state.hwDetail.ai_prompt);
          toast('已复制 AI 批改提示词，直接粘贴给 AI 即可', 'ok');
        } catch (_) {
          openModal('AI 批改提示词', `<textarea rows="8" style="width:100%">${esc(state.hwDetail.ai_prompt)}</textarea>`, [{ text: '关闭', cls: 'btn btn-primary', onClick: closeModal }]);
        }
      };
    }

    $$('#stu-filters .pill').forEach((p) => {
      p.onclick = () => {
        $$('#stu-filters .pill').forEach((x) => x.classList.remove('active'));
        p.classList.add('active');
        state.stuFilter = p.dataset.filter;
        renderStudentList();
      };
    });
    $('#stu-search').oninput = (e) => { state.stuSearch = e.target.value; renderStudentList(); };

    // 画布工具栏
    $$('.viewer-bar-mid .seg-btn').forEach((b) => {
      b.onclick = () => {
        $$('.viewer-bar-mid .seg-btn').forEach((x) => x.classList.remove('active'));
        b.classList.add('active');
        state.imgMode = b.dataset.imgmode;
        renderViewer();
      };
    });
    $('#btn-zoom-in').onclick = () => { state.zoom = Math.min(2.5, Math.round((state.zoom + 0.15) * 100) / 100); renderViewer(); };
    $('#btn-zoom-out').onclick = () => { state.zoom = Math.max(0.45, Math.round((state.zoom - 0.15) * 100) / 100); renderViewer(); };
    $('#btn-zoom-fit').onclick = () => { state.zoom = 1.0; renderViewer(); };
    $('#canvas-stage').addEventListener('wheel', (ev) => {
      if (ev.ctrlKey) {
        ev.preventDefault();
        state.zoom = Math.max(0.45, Math.min(2.5, state.zoom + (ev.deltaY < 0 ? 0.1 : -0.1)));
        renderViewer();
      }
    }, { passive: false });

    $('#btn-rotate-page').onclick = () => {
      const stu = state.curStuEdit;
      if (!stu || !stu.pages.length) return;
      const targetPages = state.activePage === 0 ? stu.pages.map((p) => p.page) : [state.activePage];
      for (const pno of targetPages) {
        let tf = stu.page_transforms.find((t) => Number(t.page) === pno);
        if (!tf) {
          tf = { page: pno, rotate_deg: 90, mirror: '' };
          stu.page_transforms.push(tf);
        } else {
          tf.rotate_deg = (Number(tf.rotate_deg || 0) + 90) % 360;
        }
      }
      setDirty(true);
      toast('已调整旋转角度，点击「保存草稿」立即生成转正预演图', 'ok');
      renderViewer();
    };

    // 右栏表单
    $('#f-skip').onchange = (e) => {
      state.curStuEdit.skip = e.target.checked;
      $('#hold-banner').classList.toggle('active', state.curStuEdit.skip);
      $('#f-hold-reason').classList.toggle('hidden', !state.curStuEdit.skip);
      setDirty(true);
    };
    $('#f-hold-reason').oninput = (e) => { state.curStuEdit.hold_reason = e.target.value; setDirty(true); };
    $('#f-comment').oninput = (e) => { state.curStuEdit.comment = e.target.value; setDirty(true); };
    $('#f-score').oninput = (e) => {
      const v = e.target.value;
      state.curStuEdit.score = v === '' ? null : Number(v);
      state.curStuEdit.score_override = v !== '';
      $('#insp-score-big').textContent = v || '--';
      setDirty(true);
    };
    $('#f-grade').onchange = (e) => { state.curStuEdit.grade = e.target.value; setDirty(true); };
    $('#f-rev').onchange = (e) => { state.curStuEdit.needs_revision = e.target.checked; setDirty(true); };

    $('#btn-rebuild-prefix').onclick = () => rebuildCommentPrefix(false);
    $('#btn-all-ok').onclick = () => {
      const stu = state.curStuEdit;
      for (const q of stu.questions) q.verdict = 'correct';
      stu.score_override = false;
      renderInspector();
      rebuildCommentPrefix(true);
    };
    $('#template').onclick=async()=>{
      const cur=state.curStuEdit;
      if(state.dirty || !cur?.revision || cur.skip) return toast('请核对题目和印章，取消留师验证并保存','err');
      if(!confirm('使用本份已核对的印章位置对齐同一作业的后续 AI 批改？仅在本机使用，替换本作业原有定位模板。'))return;
      try{
        await api('/api/template',{method:'POST',body:JSON.stringify({zuoyeId:state.curHwId,studentId:cur.studentId,revision:cur.revision})});
        toast('已设为本作业的定位模板','ok');
      } catch(e){toast(e.message,'err');}
    };
    $('#btn-add-q').onclick = () => {
      const stu = state.curStuEdit;
      const nextQid = prompt('输入题号（例如 1 或 4(1)）：', String(stu.questions.length + 1));
      if (!nextQid?.trim() || stu.questions.some(q=>q.qid===nextQid.trim())) return toast('请输入未重复的题号','err');
      stu.questions.push({ qid: nextQid.trim(), verdict: 'correct', student_answer: '手工添加', note: '' });
      state.pickingQid=nextQid.trim();
      renderViewer();
      setDirty(true);
      renderInspector();
    };

    $('#btn-save').onclick = saveCurrentStudent;
    $('#btn-submit-one').onclick = submitCurrentStudent;
    $('#btn-batch-submit').onclick = batchSubmitHomework;

    // 键盘快捷键
    window.addEventListener('keydown', (ev) => {
      if ($('#modal-dialog').open) return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
        if (state.curStuEdit) {
          ev.preventDefault();
          saveCurrentStudent();
        }
      } else if (ev.key === 'Escape') {
        if (state.pickingQid) {
          state.pickingQid = null;
          renderViewer();
          renderInspector();
        }
      } else if ((ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
        const arr = getFilteredStudents();
        if (!arr.length || !state.curStuKey) return;
        const idx = arr.findIndex((s) => String(s.studentId) === state.curStuKey);
        if (idx < 0) return;
        const nextIdx = ev.key === 'ArrowDown' ? Math.min(arr.length - 1, idx + 1) : Math.max(0, idx - 1);
        if (nextIdx !== idx) {
          ev.preventDefault();
          selectStudent(String(arr[nextIdx].studentId));
        }
      }
    });
  }

  function usageSummary(rows = []) {
    const rates={'gpt-6.2-sol':[50,2.5,250],'gpt-6.1-terra':[25,1.25,125],'gpt-6.3-astra':[200,10,1000],'gpt-6-luna':[2.5,.25,12.5]}[rows[0]?.model];
    const sum = k => rows.reduce((n,r)=>n+(r[k]||0),0);
    const credit=rates&&sum('input_tokens')?((sum('input_tokens')-sum('cached_input_tokens'))*rates[0]+sum('cached_input_tokens')*rates[1]+sum('output_tokens')*rates[2])/1e6:0;
    return (credit?'<p>标准速度估算 '+credit.toFixed(2)+' credits，平均每份 '+(credit/rows.length).toFixed(2)+'。不代表订阅实际扣减。</p>':'')+`<p>成功草稿共调用 ${sum('calls')} 次${sum('input_tokens') ? ' · 输入 ' + sum('input_tokens') + '（缓存 ' + sum('cached_input_tokens') + '）· 输出 ' + sum('output_tokens') + ' token' : ''}</p>`;
  }

  function openAccount() {
    if (state.dirty) return toast('请先保存当前草稿','err');
    let busy = false;
    async function change(desktop) {
      if (busy) return;
      if (!desktop && !$('#mobile-form').reportValidity()) return;
      busy = true;
      const status = $('#login-state');
      status.textContent = '正在连接…';
      try {
        const body = desktop ? {desktop:true} : {name:$('#teacher').value, password:$('#pass').value,
          remember:$('#remember').checked, coexist:$('#coexist').checked};
        $('#pass').value = '';
        await api('/api/account', {method:'POST',body:JSON.stringify(body)});
        location.reload();
      } catch(e) { status.textContent=e.message; busy=false; }
    }
    openModal('登录方式', `<form id="mobile-form" class="login-grid">
      <strong>${account.mobile ? '当前移动会话 · '+esc(account.label) : '当前仅复用已有电脑会话，不发起登录'}</strong>
      <div class="warning">移动登录可能替换手机会话。机构若限制设备，也可能影响电脑。无法确认时请继续复用已有会话。</div>
      <input required id="teacher" placeholder="教师账号" autocomplete="username" aria-label="教师账号">
      <input required id="pass" type="password" placeholder="密码" autocomplete="current-password" aria-label="密码">
      <label><input id="coexist" required type="checkbox"> 已确认机构允许移动端与电脑同时在线</label>
      <label><input id="remember" type="checkbox"> Windows 加密保存会话，失效后手动登录，不保存密码</label>
      <span id="login-state" role="status"></span></form>`, [
      {text:account.mobile?'退出移动会话，复用电脑':'沿用电脑会话',onClick:()=>account.mobile?change(true):closeModal()},
      {text:'使用移动接口登录',cls:'btn btn-primary',onClick:()=>change(false)}]);
    $('#mobile-form').onsubmit=e=>{e.preventDefault();change(false);};
  }

  function review(compare=false) {
    if (state.dirty) return toast('请先保存当前草稿','err');
    const rows = state.hwDetail.students.flatMap(s=>s.questions.map(q=>({s,q})));
    const ids = [...new Set(rows.map(r=>r.q.qid))].sort((a,b)=>a.localeCompare(b,'zh',{numeric:true}));
    const pending = rows.filter(({s,q})=>!s.submitted && s.skip && !q.teacher_checked)
      .sort((a,b)=>(b.q.alerts?.length||0)-(a.q.alerts?.length||0));
    if (!ids.length || (!compare && !pending.length)) return toast('没有待复核题，请在右侧核对整份作业及漏页提示');
    let index=0;
    function tile({s,q},i) {
      const mark=s.stamps.find(m=>m.qid===q.qid);
      const pg=s.pages.find(p=>p.page===mark?.page);
      return `<article class="review-card"><header><b>${esc(displayName(s))} · 第 ${esc(q.qid)} 题</b>
        <button class="btn-xs" data-open="${i}">查看整页</button></header>
        ${pg?.hd_url ? `<canvas data-src="${esc(pg.hd_url)}" data-x="${Number(mark.x_pct)}" data-y="${Number(mark.y_pct)}"></canvas>` : '<p>缺少位置，请打开整页定位</p>'}
        <p>学生原答　<b>${esc(q.student_answer||'未识别')}</b>　标准　${esc(q.expected||'参照答案页')}</p>
        <p>独立转录　${esc(q.transcript||'—')}　当前判定　${esc(({correct:'对',wrong:'错',half:'半对'})[q.verdict]||'待确认')}</p>
        <div class="warning">${esc(q.alerts?.join(' · ')||s.hold_reason||q.note||'')}</div></article>`;
    }
    function show(list) {
      $('#cards').innerHTML=list.map(tile).join('');
      $$('#cards [data-open]').forEach(el=>el.onclick=()=>{
        const {s,q}=list[Number(el.dataset.open)];
        closeModal();selectStudent(String(s.studentId));
        state.activePage=s.stamps.find(m=>m.qid===q.qid)?.page||0;renderViewer();
      });
      const watch=new IntersectionObserver(entries=>entries.forEach(({target:c,isIntersecting})=>{
        if(!isIntersecting)return;
        watch.unobserve(c);
        const image=new Image();
        image.onload=()=>{
          const w=image.width,h=image.height, x=Number(c.dataset.x)/100,y=Number(c.dataset.y)/100;
          const left=Math.max(0,x-.55)*w,top=Math.max(0,y-.18)*h;
          c.width=Math.min(w,(x+.72)*w)-left;c.height=Math.min(h,(y+.24)*h)-top;
          c.getContext('2d').drawImage(image,-left,-top);
        };
        image.src=c.dataset.src;
      }));
      $$('#cards canvas').forEach(c=>watch.observe(c));
    }
    if (compare) {
      openModal('全班同题对照',`<select id="pick-q" class="select-compact">${ids.map((id,i)=>{
        const group=rows.filter(r=>r.q.qid===id);
        const wrong=group.filter(r=>['wrong','half'].includes(r.q.verdict)).length;
        return `<option value="${i}">第 ${esc(id)} 题 · 错或半对 ${wrong}/${group.length} ${group.length>=5 && wrong/group.length>=.6?'· 请检查标准答案':''}</option>`;
      }).join('')}</select> <label><input id="only-wrong" type="checkbox">只看错题和半对</label> <button id="focus-one" class="btn-xs">仅重批这道题</button><div id="cards" class="grid-cards"></div>`,[{text:'关闭',onClick:closeModal}]);
      function refresh(){
        show(rows.filter(r=>r.q.qid===ids[Number($('#pick-q').value)] && (!$('#only-wrong').checked||['half','wrong'].includes(r.q.verdict)))
          .sort((a,b)=>String(a.q.student_answer).localeCompare(String(b.q.student_answer))));
      }
      $('#focus-one').onclick=async()=>{
        const focus=ids[Number($('#pick-q').value)];
        const targets=rows.filter(r=>r.q.qid===focus && !r.s.submitted && r.s.revision &&
          (!$('#only-wrong').checked||['wrong','half'].includes(r.q.verdict)));
        if(!targets.length)return toast('本组没有未提交的有效草稿','err');
        if(!confirm('确认已核对结构化答案？将用默认引擎重批第 '+focus+' 题，共 '+targets.length+' 人，最多 '+targets.length*3+' 次调用。保留印章位置和其他题判定，覆盖该题手改，全部转入待复核。'))return;
        try{
          closeModal();
          await beginGrade({zuoyeId:state.curHwId,focus,answer_confirmed:true,student_ids:targets.map(r=>r.s.studentId)});
        }catch(e){closeModal();toast(e.message,'err');}
      };
      $('#pick-q').onchange=$('#only-wrong').onchange=refresh;refresh();return;
    }
    let busy=false;
    async function next(v) {
      if (busy) return;
      if(v){
        busy=true;
        const {s,q}=pending[index];
        selectStudent(String(s.studentId));
        const selected=state.curStuEdit.questions.find(t=>t.qid===q.qid);
        selected.verdict=v;selected.teacher_checked=true;
        state.curStuEdit.score_override=false;
        recomputeFromQuestions(); rebuildCommentPrefix(false);
        const saved=await saveCurrentStudent();
        busy=false;
        if(!saved) return;
      }
      if(++index===pending.length){closeModal();toast('逐题复核结束，请检查整份评语和印章，再取消留师验证并保存');return;}
      draw();
    }
    function draw(){
      openModal('逐题复核　'+(index+1)+' / '+pending.length,'<div id="cards"></div><small>判定后自动保存并跳到下一题。保留整份待复核标记，不提交。</small>',
        ['A 对','S 半对','D 错','F 暂存'].map((text,i)=>({text,onClick:()=>next(['correct','half','wrong',null][i])})));
      show([pending[index]]);
    }
    draw();
    const dlg=$('#modal-dialog');
    dlg.onkeydown=e=>{
      const i='asdf'.indexOf(e.key.toLowerCase());
      if(i>=0 && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey){e.preventDefault();$('#modal-foot').children[i].click();}
    };
    dlg.addEventListener('close',()=>{dlg.onkeydown=null;},{once:true});
  }

  bindEvents();
  $('#risk').onclick=()=>review();
  $('#compare').onclick=()=>review(true);
  $('#account').onclick=openAccount;
  api('/api/account').then(data=>{
    account=data;
    $('#account').textContent=data.mobile?'移动 · '+data.label:'登录方式';
    loadAiSettings();
    loadHomeworks();
    api('/api/task/current').then(({task})=>{
      const [profile,recent]=(sessionStorage.getItem('grade-job')||'').split('|');
      return followGrade(task?.id || (profile===account.profile?recent:''));
    }).catch(()=>toast('旧服务不支持实时进度，请重新双击桌面改作业打开新版','err'));
  }).catch(e=>{$('#conn-badge').textContent='工作台版本已更新，请重新打开新版服务';toast(e.message,'err');});
})();
