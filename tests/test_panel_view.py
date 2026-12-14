"""Exercise the browser-side MCP bridge with synthetic snapshots."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PANEL = Path(__file__).resolve().parents[1] / "plugins/codex-director/assets/threads.html"
CHROME = (
    os.environ.get("PANEL_CHROME") or shutil.which("chromium") or shutil.which("google-chrome")
    or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
)
FIXTURE = r"""<!doctype html><meta charset="utf-8">
<body data-result="waiting">
<style>iframe{width:240px;height:720px;border:0}</style>
<script>
const assert=(ok,label)=>{if(!ok)throw new Error(label)};
const send=(frame,payload)=>frame.contentWindow.postMessage({jsonrpc:'2.0',...payload},'*');
const poll=async check=>{
  for(let i=0;i<120;i++){
    if(check())return;
    await new Promise(resolve=>setTimeout(resolve,20));
  }
  throw new Error('timed out waiting for expected UI');
};
function frame(view){
  const element=document.createElement('iframe');
  element.src=view+'.html';document.body.append(element);
  return element;
}
const info={
  paired:true, project_id:'fixture-project',
  project_name:'一个特别长而且应该在窄栏里省略的示例项目名称', coordinator_id:'owner', coordinator_name:'示例协调者',
  threads:[
    {thread_id:'owner',status:'completed'},
    {thread_id:'ready',status:'ready'},
    {thread_id:'enrolled-done',status:'ready',enrolled:true,display_status:'completed',summary:'原串交付 · 已编译'},
    {thread_id:'enrolled-busy',status:'ready',enrolled:true,display_status:'running',summary:'校验数据'},
    {thread_id:'enrolled-idle',status:'ready',enrolled:true,display_status:null,summary:'已纳入 · 暂无可核实的任务'},
    {thread_id:'removed',status:'ready',enrolled:true,display_status:'completed',excluded:true},
    {thread_id:'excluded',status:'waiting',excluded:true},
    {thread_id:'archived',status:'archived'},
    {thread_id:'not-assigned',status:'running',display_status:null},
    {thread_id:'decision',status:'review',display_status:'waiting',
      title:'一个特别长的执行串名称用来检验窄栏不会挤掉原串入口',summary:'示例需要用户决定',updated_at:'2026-12-12T08:42:00Z'},
    {thread_id:'queued',status:'completed',queued_count:2,title:'新派工'},
    {thread_id:'handoff',status:'pending',display_status:'running',display_reason:'待前置步骤达标',title:'接力任务'},
    {thread_id:'interrupted',status:'blocked',summary:'本轮已中断',title:'中断样例'},
    {thread_id:'unconfirmed',status:'unconfirmed',title:'未知样例'},
    {thread_id:'legacy-review',status:'review',title:'答复待核实'},
    {thread_id:'legacy-delivery',status:'review',status_turn_id:'turn',title:'旧交付'},
    {thread_id:'delivered',status:'review',display_status:'completed',title:'实际交付'}
  ]
};
const usage={total_tokens:142800,models:[
  {model:'gpt-6.2-sol',input_tokens:60000,output_tokens:28200,total_tokens:88200},
  {model:'很长的模型标识符'.repeat(12),input_tokens:33000,output_tokens:21600,total_tokens:54600}
]};
let panel,entry,receipt,baseCalls=0,usageCalls=0,opens=0,updated=false,switched=false,bridgeError;
window.addEventListener('message',event=>{
  const source=[panel,entry,receipt].find(candidate=>candidate?.contentWindow===event.source);
  if(!source)return;
  const {id,method,params}=event.data;
  const reply=result=>send(source,{id,result});
  const wrap=structuredContent=>({structuredContent});
  try{
    if(method==='ui/initialize'){
      reply({hostContext:{theme:source===entry?'dark':'light'}});
    }else if(method==='ui/notifications/initialized' && source===receipt){
      const seed={...info,receipt_turn:'dispatch',finished:true,
        threads:[{thread_id:'decision',title:'执行串',status:'review',task_title:'核对第 3 章'}]};
      send(receipt,{method:'ui/notifications/tool-result',params:wrap(seed)});
    }else if(method==='ui/request-display-mode'){
      assert(source===entry && params.mode==='fullscreen','entry presentation');
      reply({mode:'fullscreen'});
    }else if(method==='tools/call'){
      const {name,arguments:args}=params;
      if(name==='open_thread'){
        assert(args.thread_id==='decision' && !args.view_key,'registered chat navigation');
        if(source===panel)assert(args.panel_session==='bound','open with the verified session');
        ++opens;reply(wrap({opened:false,title:'执行串',url:'codex://threads/decision'}));
      }else{
        assert(name==='snapshot','the panel can only read or navigate');
        if(args.include_usage){
          assert(source===panel,'other surfaces should not request usage separately for v2 or receipts');
          assert(args.panel_session==='bound','usage with the verified session');
          assert(!source.contentDocument.getElementById('full').hidden,'base content visible before usage');
          ++usageCalls;reply(usageCalls===1?wrap({paired:true,usage_error:'用量暂不可用'}):wrap({paired:true,usage}));
        }else if(source===panel && ++baseCalls===1){
          reply(wrap({paired:false,panel_state:'identity_missing',message:'未能核实原聊天。'}));
        }else if(source===panel && baseCalls===2){
          reply(wrap({paired:false,panel_state:'load_error',message:'示例读取失败。'}));
        }else if(source===panel && baseCalls===3){
          send(panel,{method:'ui/notifications/tool-result',params:wrap({paired:false,panel_state:'identity_missing'})});
          reply(wrap({paired:false,panel_state:'verify',panel_session:'bound'}));
        }else if(source===entry){
          reply(wrap({...info,token_usage:usage}));
        }else if(switched){
          assert(!args.panel_session && !args.view_key,'discard the old project session');
          reply(wrap({paired:false,panel_state:'unpaired',message:'暂时无法核实当前聊天的项目归属。'}));
          send(panel,{method:'ui/notifications/tool-result',params:wrap(info)});
        }else{
          assert(args.panel_session==='bound' && !args.view_key,'refresh with the verified session');
          const threads=updated?info.threads.map(row=>row.thread_id==='interrupted'?
            {...row,status:'review',display_status:'completed',summary:'已重新交付'}:row):info.threads;
          reply(wrap({...info,threads}));
        }
      }
    }
  }catch(error){bridgeError=error;reply({isError:true})}
});
(async()=>{
  panel=frame('panel');
  const p=id=>panel.contentDocument.getElementById(id);
  const group=id=>panel.contentDocument.querySelector('[data-group="'+id+'"].bucket');
  await poll(()=>p('retry') && !p('retry').hidden);
  assert(p('status').textContent.includes('原聊天') && p('pair').hidden,'no key prompt on missing identity');
  p('retry').click();
  await poll(()=>p('status').textContent.includes('加载失败'));
  assert(p('pair').hidden,'no key prompt on load error');
  p('retry').click();
  await poll(()=>p('usage-retry') && !p('usage-retry').hidden);
  assert(panel.contentDocument.querySelectorAll('.bucket').length===3,'exactly three groups');
  assert(group('waiting').querySelector('.count').textContent==='1','delivered reply still waiting on user');
  assert(group('running').querySelector('.count').textContent==='6','unfinished work and active enrolled chat');
  assert(group('completed').querySelector('.count').textContent==='3','include verified enrolled delivery');
  assert(group('completed').textContent.includes('原串交付 · 已编译'),'real native delivery');
  assert(group('running').textContent.includes('校验数据'),'active enrolled chat');
  const idle=p('buckets').querySelector('[data-thread="enrolled-idle"]');
  assert(idle?.textContent.includes('暂无可核实') && !idle.closest('.bucket'),'idle membership outside task counts');
  assert(!p('buckets').querySelector('[data-thread="ready"],[data-thread="removed"]'),'no candidate or excluded chat');
  assert(group('running').textContent.includes('本轮已中断') && group('running').textContent.includes('原生队列 2 项'),
    'real interruption and queue causes');
  assert(group('running').textContent.includes('待前置步骤达标'),'preserve a real dependency reason');
  assert(!p('full').hidden && !p('usage').open,'usage failure does not hide the board or open details');
  assert(!p('full').querySelector('.row-menu,#memory-card,#organize-threads'),'no management controls');
  p('usage-retry').click();
  await poll(()=>p('usage-total').textContent==='142.8K');
  p('usage').open=true;
  const root=panel.contentDocument.documentElement;
  assert(root.scrollWidth===root.clientWidth,'no page overflow at 240px with expanded model usage');
  group('waiting').querySelector('[data-thread="decision"]').click();
  await poll(()=>!p('fallback').hidden);
  assert(p('url').value==='codex://threads/decision','show only the authorized fallback returned by the host');

  updated=true;
  panel.contentWindow.dispatchEvent(new Event('focus'));
  await poll(()=>group('completed').textContent.includes('已重新交付'));
  switched=true;
  send(panel,{method:'ui/notifications/host-context-changed',params:{conversationId:'other'}});
  await poll(()=>p('status').textContent.includes('项目归属'));
  assert(p('full').hidden && !p('title').textContent && !p('buckets').textContent,'discard the old project view');
  p('retry').click();
  await poll(()=>!p('retry').hidden);
  assert(p('full').hidden && !p('title').textContent,'late launch data must not restore the old project');

  entry=frame('entry');
  const e=id=>entry.contentDocument.getElementById(id);
  await poll(()=>e('entry') && !e('entry').hidden);
  e('entry-open').click();
  await poll(()=>!e('full').hidden && e('usage-total').textContent==='142.8K');

  receipt=frame('receipt');
  const r=id=>receipt.contentDocument.getElementById(id);
  await poll(()=>r('receipt')?.textContent.includes('核对第 3 章'));
  r('receipt').querySelector('a').click();
  await poll(()=>!r('fallback').hidden);
  assert(opens===2 && usageCalls===2 && !bridgeError,'isolated navigation and usage calls');
  document.body.setAttribute('data-result','passed');
})().catch(error=>{
  document.body.setAttribute('data-result','failed');
  document.body.append((bridgeError || error).message);
});
</script>"""


class PanelView(unittest.TestCase):
    def test_read_only_view_recovers_without_blocking_on_usage(self):
        if not Path(CHROME).is_file():
            self.skipTest("Set PANEL_CHROME to an installed Chromium executable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = PANEL.read_text(encoding="utf-8").replace("__DIRECTOR_VERSION__", "3.0.1")
            for view in ("panel", "entry", "receipt"):
                (root / f"{view}.html").write_text(page.replace("__DIRECTOR_VIEW__", view), encoding="utf-8")
            fixture = root / "fixture.html"
            fixture.write_text(FIXTURE, encoding="utf-8")
            result = subprocess.run(
                [CHROME, "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--no-first-run", "--allow-file-access-from-files",
                 "--host-resolver-rules=MAP * ~NOTFOUND", "--window-size=820,800",
                 "--virtual-time-budget=3500", f"--user-data-dir={root / 'profile'}", "--dump-dom",
                 fixture.as_uri()],
                capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
            )
        self.assertIn('data-result="passed"', result.stdout.split("<script>", 1)[0], result.stdout[-400:])


if __name__ == "__main__":
    unittest.main()
