import {heading, panel} from '../components/common/heading.js';
import {records} from '../components/common/records.js';
import {badge} from '../components/common/status.js';
import {auditLabels, statusLabels} from '../constants/workflow.js';
import {topic} from '../constants/project.js';
import {date, esc} from '../utils/dom.js';

const ACTIVE = ['queued', 'running', 'waiting'];

export function runsPage(state, identity) {
  const selected = state.runs.find(row=>row.id===identity) || state.runs[0];
  const cases = new Map(state.cases.map(row=>[row.id, row.title]));
  const rows = state.runs.map(row=>[`<a href="#runs/${row.id}">${esc(cases.get(row.case_id) || row.case_id)}</a>`, badge(row.status), esc(row.owner), esc(date(row.created_at))]);
  const result = state.evidence.find(row=>row.run_id===selected?.id);
  const active = selected && ACTIVE.includes(selected.status);
  const canCancel = selected && state.session.role==='operator' && ACTIVE.includes(selected.status);
  const detail = selected ? `<h2>${esc(cases.get(selected.case_id) || selected.case_id)}</h2>
    <p data-testid="run-status">${badge(selected.status)}</p>
    <dl><dt>启动时间</dt><dd>${esc(date(selected.started_at))}</dd><dt>完成时间</dt><dd>${esc(date(selected.finished_at))}</dd></dl>
    ${selected.error ? `<p class="error">${esc(selected.error)}</p>` : ''}
    ${active?'<p class="note">后台处理中，记录会自动刷新。相同菜单与配方的批次共用一次路径展算，等待中的批次在展算完成后按各自库存和包装出单。</p>':''}
    ${selected.status==='cancelled'?'<p class="note">该批次已撤回，不会生成备料单。</p>':''}
    ${canCancel?'<form id="cancel-form"><input type="hidden" name="run_id" value="'+selected.id+'"><button class="secondary" type="submit">撤回该批次</button></form>':''}
    ${result?`<a class="button" href="#evidence/${result.id}">查看业务证据</a>`:''}` : '<h2>执行记录</h2><p>从档案创建一条执行记录后，可在此查看进度。</p>';
  const audit = state.audit.filter(x=>selected && x.reference===String(selected.id) && ['enqueue','complete','failed','cancel'].includes(x.action));
  return `${heading(topic.modules[2], `${state.spec.entity_labels[1]}与后台处理进度`, '<button class="secondary" type="button" id="refresh">刷新记录</button>')}
    <div class="spread"><section>${records(['档案','状态','经办','提交时间'], rows, '暂无执行记录。')}</section><aside class="brief">${detail}</aside></div>
    ${audit.length?panel('操作记录', records(['操作者','操作','时间'], audit.map(x=>[esc(x.actor),esc(auditLabels[x.action]||statusLabels[x.action]||'提交执行'),esc(date(x.created_at))]))):''}`;
}

export function bindRuns(api, update, fail) {
  document.getElementById('refresh')?.addEventListener('click', update);
  const form = document.getElementById('cancel-form');
  form?.addEventListener('submit', async event=>{
    event.preventDefault();
    const runId = new FormData(form).get('run_id');
    try {
      await api(`/runs/${runId}/cancel`, {method:'POST'});
      await update();
    } catch (error) { fail(error); }
  });
}
