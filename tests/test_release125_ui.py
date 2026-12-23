"""Built 1.2.5 interface and offline media controls with entirely synthetic data."""
import base64
import functools
import hashlib
import http.server
import json
import io
import math
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from playwright.sync_api import expect, sync_playwright
from PIL import Image

from core.data import Archive
from core.exporting import export_session
from core.account_exporting import write_collection
from core.resources import ResourceStore
from tests.test_core import fixture, SESSION
from tests.test_resources import PNG, ASSETS
from tests.test_inline_faces import PANEL_ORDER

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Release125UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(QuietHandler, directory=str(ROOT)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True);cls.thread.start()
        cls.runtime = sync_playwright().start()
        cls.browser = cls.runtime.chromium.launch(channel='msedge', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.runtime.stop();cls.server.shutdown();cls.server.server_close();cls.thread.join()

    def app(self, invalid_timestamp=False, viewport=None, device_scale_factor=1, last_export_sessions=(), tasks=()):
        context = self.browser.new_context(viewport=viewport or {'width':1080, 'height':800},
                                           device_scale_factor=device_scale_factor, reduced_motion='reduce')
        self.addCleanup(context.close)
        page = context.new_page()
        if invalid_timestamp:
            page.add_init_script('window.__invalidTimestamp=true')
        page.add_init_script('window.__lastExportSessions=' + json.dumps(last_export_sessions))
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        image = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        page.add_init_script('window.__image=' + json.dumps(image) + ';window.__fixtureTasks=' + json.dumps(tasks) + r''';
          window.__calls=[];window.__payloads=[];window.__assetPayloads=[];window.__prefs={zip:false,encrypt:false,has_password:false};
          window.__exportActions=[];
          const online={configured:false,checking:false,initial_check_done:true,revision:0,error:'',has_update:false,unread_count:0,announcements:[],download:{status:'idle'}};
          const state={version:'1.2.5',theme:'light',accent:'violet',appearance:{},accents:[],export_dir:'Synthetic exports',image_recovery_skip_help:localStorage.getItem('synthetic-recovery-skip')==='true',
            moments_timeline_help_hidden:localStorage.getItem('synthetic-moments-help-hidden')==='true',
            favorites_help_hidden:localStorage.getItem('synthetic-favorites-help-hidden')==='true',
            storage_dir:'D:/Synthetic cache',storage_busy:false,storage_warning:'',tasks:window.__fixtureTasks,online,
            session_sort:{field:'lastActivity',order:'desc'},last_export_available:window.__lastExportSessions.length>0,
            library:{name:'Synthetic',profile:{name:'Synthetic',wxid:'synthetic'},live:true,demo:false}};
          const sessions=[{username:'friend',display:'普通好友',category:'friend'},{username:'gh_sample',display:'示例公众号',category:'official'},
            {username:'filehelper',display:'文件传输助手',category:'other'},{username:'sample@chatroom',display:'合成群',category:'group',is_group:true}]
            .map(row=>({...row,last_time:1800000000,avatar_url:'',summary:''}));
          if(window.__invalidTimestamp)sessions[0].last_time=1e300;
          window.pywebview={api:{invoke:async(action,payload={})=>{
            window.__calls.push(action);let result={ok:true};
            if(action==='state')result=state;
            else if(action==='last_export_sessions')result=window.__lastExportSessions;
            else if(action==='detect')result={running:false,accounts:[{id:'synthetic-account',name:'Synthetic',wxid:'synthetic',connected:true}]};
            else if(action==='sessions')result=sessions;
            else if(action==='settings'){
              Object.assign(state,payload);
              if(typeof payload.image_recovery_skip_help==='boolean')localStorage.setItem('synthetic-recovery-skip',String(payload.image_recovery_skip_help));
              if(typeof payload.moments_timeline_help_hidden==='boolean')localStorage.setItem('synthetic-moments-help-hidden',String(payload.moments_timeline_help_hidden));
              if(typeof payload.favorites_help_hidden==='boolean')localStorage.setItem('synthetic-favorites-help-hidden',String(payload.favorites_help_hidden));
              result=state;
            }
            else if(action==='tutorial_status')result={seen:true};
            else if(action==='startup_reconnect')result={skipped:true};
            else if(action==='archive_preferences'){
              if(window.__failPreferences && Object.keys(payload).length)throw new Error('Synthetic write failure');
              for(const key of ['zip','encrypt'])if(typeof payload[key]==='boolean')window.__prefs[key]=payload[key];
              if(payload.password)window.__prefs.has_password=true;
              if(window.__prefs.encrypt)window.__prefs.zip=true;
              result=window.__prefs;
            }else if(action==='export'){window.__payloads.push(payload);result={job:'synthetic-export'};}
            else if(action==='account_assets')result={available:true,total:2,count:2,groups:[{id:'favorites',name:'合成表情',count:2}],posts:[],selection:{label:'我的朋友圈'}};
            else if(action==='export_account'){window.__assetPayloads.push(payload);result={job:'synthetic-assets'};}
            else if(action==='delete_tasks'){
              const previous=state.tasks.length;
              state.tasks=state.tasks.filter(task=>!payload.ids.includes(task.id)
                || (payload.category!=='all' && task.category!==payload.category)
                || ['queued','running'].includes(task.status));
              result={state,deleted:previous-state.tasks.length};
            }
            else if(action==='open_task_folder'||action==='open_export'||action==='source')window.__exportActions.push({action,payload});
            else if(action==='storage_info')result={path:state.storage_dir,bytes:2048,roots:[{path:state.storage_dir,current:true,bytes:2048,categories:{archives:1024,previews:1024}}]};
            else if(action==='storage_cleanup'||action==='choose_cache')result={job:'synthetic-storage'};
            else if(action==='choose_diagnostics')result={path:'Synthetic report.json'};
            else if(action==='qce_preview')result={messages:[{msgId:'0_1_1',msgSeq:1,msgTime:1800000000,senderUid:'friend',senderUin:'',senderAvatar:'',
              richContent:{media:{session:'friend',shard:0,local_id:1,server_id:'1',kind:'image'}},elements:[{textElement:{content:'[图片]'}}],sendType:0,
              peerUin:'friend',chatType:1,subMsgType:0,sendNickName:'普通好友'}],totalCount:1,currentPage:1,totalPages:1,hasNext:false};
            else if(action==='preview_media')result={kind:'image',url:window.__image,notice:''};
            else if(action==='online_status'||action==='online_check')result=online;
            else if(action.startsWith('window_'))result={maximized:false};
            return {result:structuredClone(result)};
          }}};
        ''')
        page.goto(f'http://127.0.0.1:{self.server.server_port}/ui-qce/index.html')
        page.wait_for_function('() => window.__ready===true && window.__wce.sessions.length===4')
        return page, errors

    def test_last_export_restores_available_conversations_without_starting_export(self):
        page, errors = self.app(last_export_sessions=['friend', 'sample@chatroom', 'removed-chat'])
        page.evaluate("window.__wce.setTab('sessions')")
        page.get_by_role('button',name='最近活跃',exact=True).click()
        menu = page.get_by_role('menu')
        self.assertEqual(menu.get_by_role('menuitem').first.inner_text(), '上一次导出')
        menu.get_by_role('menuitem',name='上一次导出',exact=True).click()
        page.get_by_text('已选择 2 项',exact=True).wait_for()
        self.assertEqual(page.evaluate('window.__payloads.length'),0)
        page.get_by_role('button',name='最近活跃',exact=True).wait_for()
        page.get_by_role('button',name='设置并导出',exact=True).click()
        page.get_by_role('button',name='开始批量导出',exact=True).click()
        page.wait_for_function('() => window.__payloads.length===1')
        self.assertEqual(set(page.evaluate('window.__payloads[0].sessions')),{'friend','sample@chatroom'})
        self.assertEqual(errors,[])

    def test_completed_task_resource_help_shows_counts_on_hover_and_keyboard_focus(self):
        tasks = [
            dict(id='mixed', kind='export', category='sessions', format='sqlite', title='有缺失资源的会话', status='completed',
                 resource_summary=dict(available=41, missing=30, encrypted=2, unsupported=0, corrupt=1)),
            dict(id='skipped', kind='export', category='sessions', format='sqlite', title='仅跳过附件的会话', status='completed',
                 resource_summary=dict(skipped=4)),
        ]
        page, errors = self.app(tasks=tasks)
        page.locator('#nav-tasks').click()
        hint = page.get_by_role('button',name='资源导出详情',exact=True)
        self.assertEqual(hint.count(),1)
        self.assertTrue(page.get_by_text('已跳过 4 项资源',exact=True).is_visible())
        hint.hover()
        tooltip = page.locator('[data-slot=tooltip-content]')
        tooltip.wait_for(state='visible')
        self.assertEqual(tooltip.locator('p').first.inner_text(),'已导出 41 个资源')
        self.assertEqual(tooltip.locator('dt').all_inner_texts(),['缺失','加密','格式不支持','校验失败'])
        self.assertEqual(tooltip.locator('dd').all_inner_texts(),['30','2','0','1'])
        self.assertIn('重新连接并整理微信',tooltip.inner_text())
        self.assertIn('恢复图片读取',tooltip.inner_text())
        self.assertIn('重新下载',tooltip.inner_text())
        page.mouse.move(10,10,steps=8)
        tooltip.wait_for(state='hidden')
        hint.focus()
        tooltip.wait_for(state='visible')
        page.keyboard.press('Escape')
        tooltip.wait_for(state='hidden')
        page.get_by_title('切换亮暗', exact=True).click()
        page.wait_for_function("document.documentElement.classList.contains('dark')")
        hint.hover()
        tooltip.wait_for(state='visible')
        expect(tooltip.locator('svg')).to_have_count(0)
        self.assertEqual(tooltip.evaluate('el => getComputedStyle(el).borderBottomWidth'), '1px')
        self.assertEqual(errors,[])

    def test_incremental_export_previews_once_then_uses_task_progress_and_completion(self):
        task = dict(id='initial', kind='export', category='sessions', format='html', title='单人归档',
                    status='completed', incremental=True)
        page, errors = self.app(tasks=[task, dict(task, id='legacy', incremental=False),
                                     dict(task, id='pending', status='queued')])
        page.evaluate("""() => {
          const api=window.pywebview.api, invoke=api.invoke;
          window.previews=[]; window.starts=[];
          api.invoke=async(action,payload)=>{
            if(action==='preview_incremental'){
              window.previews.push(payload);
              await new Promise(resolve=>window.finishPreview=resolve);
              return {result:{token:'checked',name:'普通好友',updated_at:'2026-12-10T14:30',count:900,batch:0,
                choices:[{direction:'after',added:17,changed:1,legacy:false,remote:true}]}};
            }
            if(action==='start_incremental'){
              window.starts.push(payload);
              await new Promise(resolve=>window.finishStart=resolve);
              window.__fixtureTasks.unshift({id:'new',kind:'export',category:'sessions',format:'html',
                title:'更新普通好友',status:'running',progress:42});
              return {result:{job:'new'}};
            }
            return invoke(action,payload);
          };
        }""")
        trigger = page.get_by_role('button', name='增量更新', exact=True)
        expect(trigger).to_have_count(1)
        page.locator('#nav-tasks').click()
        expect(trigger).to_have_text('')
        expect(trigger).to_have_attribute('title', '增量更新')
        expect(trigger.locator('svg')).to_be_visible()
        for title in ('打开文件位置', '打开导出文件'):
            sibling = trigger.locator('..').get_by_title(title, exact=True)
            expect(sibling).to_have_class(trigger.get_attribute('class'))
        trigger.evaluate('button=>{button.click();button.click()}')
        dialog = page.get_by_role('dialog', name='增量更新', exact=True)
        expect(dialog.get_by_text('正在核对归档…', exact=True)).to_be_visible()
        expect(dialog.locator('.frosted-dialog')).to_have_count(1)
        start = dialog.get_by_role('button', name='开始更新', exact=True)
        expect(start).to_be_disabled()
        self.assertEqual(page.evaluate('window.previews'), [dict(id='initial', request=1)])
        page.evaluate('window.finishPreview()')
        for text in ('普通好友','上次更新 2026-12-10 14:30','已有 900 条','新增 17 条','沿用上次设置，允许联网补充新增消息的资源。'):
            expect(dialog.get_by_text(text, exact=True)).to_be_visible()
        expect(dialog.get_by_role('group', name='补充范围')).to_have_count(0)
        start.evaluate('button=>{button.click();button.click()}')
        expect(dialog.get_by_role('button', name='正在提交…', exact=True)).to_be_disabled()
        page.keyboard.press('Escape')
        expect(dialog).to_be_visible()
        page.evaluate('window.finishStart()')
        expect(dialog).to_be_hidden()
        expect(page.get_by_text('42%', exact=True)).to_be_visible()
        self.assertEqual(page.evaluate('window.starts'), [dict(token='checked', direction='after')])
        page.evaluate("window.__fixtureTasks[0].status='completed'")
        expect(page.locator('[data-qce-toaster]').get_by_text('导出完成', exact=True)).to_have_count(1)
        self.assertEqual(errors, [])

    def test_incremental_cancel_ignores_stale_preview_and_empty_snapshot(self):
        task = dict(id='slow', kind='export', category='sessions', format='html', title='旧归档',
                    status='completed', incremental=True)
        page, errors = self.app(tasks=[task])
        page.evaluate("""() => {
          const api=window.pywebview.api, invoke=api.invoke;
          window.picked=0;
          api.invoke=async(action,payload)=>{
            if(action==='preview_incremental'){
              await new Promise(resolve=>window.latePreview=resolve);
              return {result:{token:'old',name:'过期结果',updated_at:'2026-12-01',count:3,batch:0,
                choices:[{direction:'after',added:7,changed:1,legacy:false,remote:false}]}};
            }
            if(action==='choose_incremental'){
              if(++window.picked===1)return {result:{cancelled:true}};
              return {result:{token:'other',name:'另一份归档',updated_at:'2026-12-15',count:25,batch:0,choices:[]}};
            }
            return invoke(action,payload);
          };
        }""")
        page.locator('#nav-tasks').click()
        page.get_by_role('button', name='增量更新', exact=True).click()
        dialog = page.get_by_role('dialog', name='增量更新', exact=True)
        dialog.get_by_role('button', name='取消', exact=True).click()
        expect(dialog).to_be_hidden()
        choose = page.get_by_role('button', name='增量', exact=True)
        choose.click()
        page.wait_for_function('window.picked===1')
        expect(dialog).to_be_hidden()
        choose.click()
        expect(dialog.get_by_text('暂无新增消息', exact=True)).to_be_visible()
        page.evaluate('window.latePreview()')
        expect(dialog.get_by_role('button')).to_have_count(1)
        expect(dialog.get_by_text('另一份归档', exact=True)).to_be_visible()
        dialog.get_by_role('button', name='知道了', exact=True).click()
        expect(dialog).to_be_hidden()
        self.assertIn('cancel_incremental_preview', page.evaluate('window.__calls'))
        self.assertNotIn('start_incremental', page.evaluate('window.__calls'))
        self.assertEqual(errors, [])

    def test_incremental_can_reselect_archive_without_task_history(self):
        page, errors = self.app()
        page.evaluate("""() => {
          const api=window.pywebview.api,invoke=api.invoke;
          window.picks=0;
          api.invoke=async(action,payload)=>{
            if(action==='choose_incremental'){
              if(++window.picks===1)return {error:'请选择完整的归档目录'};
              return {result:{token:'moved',name:'移动后的归档',updated_at:'2026-12-10',count:20,batch:0,
                choices:[{direction:'after',added:8,changed:1,legacy:false,remote:false}]}};
            }
            if(action==='start_incremental')return {error:'快照已变化，请重新核对'};
            return invoke(action,payload);
          };
        }""")
        page.locator('#nav-tasks').click()
        page.get_by_role('button', name='增量', exact=True).click()
        dialog = page.get_by_role('dialog', name='增量更新', exact=True)
        expect(dialog.get_by_role('alert')).to_have_text('请选择完整的归档目录')
        choose = dialog.get_by_role('button', name='重新选择归档', exact=True)
        choose.click()
        expect(dialog.get_by_text('移动后的归档', exact=True)).to_be_visible()
        dialog.get_by_role('button', name='开始更新', exact=True).click()
        expect(dialog.get_by_role('alert')).to_have_text('快照已变化，请重新核对')
        expect(choose).to_be_enabled()
        self.assertEqual(errors, [])

    def test_incremental_batch_directions_reset_to_latest_on_each_preview(self):
        page, errors = self.app()
        page.locator('#nav-tasks').click()
        page.evaluate("""() => {
          const api=window.pywebview.api,invoke=api.invoke;
          window.starts=[];
          api.invoke=async(action,payload)=>{
            if(action==='choose_incremental')return {result:{token:'batch',name:'我的归档',updated_at:'2026-12-10',
              count:71,batch:12,choices:[
                {direction:'before',added:7,changed:2,legacy:true,remote:false},
                {direction:'after',added:11,changed:1,legacy:false,remote:true},
                {direction:'both',added:18,changed:3,legacy:true,remote:true}
              ]}};
            if(action==='start_incremental'){
              window.starts.push(payload);
              return {result:{job:'batch-update'}};
            }
            return invoke(action,payload);
          };
        }""")
        dialog = page.get_by_role('dialog', name='增量更新', exact=True)
        options = dialog.get_by_role('group', name='补充范围', exact=True)
        latest = options.get_by_role('button', name='补最新的 11 条', exact=True)
        for button,changed,legacy,remote in [('两边都补 18 条',3,1,1), ('补更早的 7 条',2,1,0), (None,1,0,1)]:
            page.get_by_role('button', name='增量', exact=True).click()
            expect(dialog.get_by_text('12 个会话中有 1 个可更新', exact=True)).to_be_visible()
            expect(latest).to_have_attribute('aria-pressed', 'true')
            if button:
                selected = options.get_by_role('button', name=button, exact=True)
                selected.click()
                expect(selected).to_have_attribute('aria-pressed', 'true')
                expect(latest).to_have_attribute('aria-pressed', 'false')
            expect(dialog.get_by_text(f'12 个会话中有 {changed} 个可更新', exact=True)).to_be_visible()
            expect(dialog.get_by_text('请确认账号和会话内容无误')).to_have_count(legacy)
            expect(dialog.get_by_text('允许联网补充')).to_have_count(remote)
            dialog.get_by_role('button', name='开始更新', exact=True).click()
            expect(dialog).to_be_hidden()
        self.assertEqual(page.evaluate('window.starts'),
                         [dict(token='batch', direction=d) for d in ('both','before','after')])
        self.assertEqual(errors, [])

    def test_incremental_legacy_earlier_only_and_error_contrast_in_both_themes(self):
        page, errors = self.app()
        page.locator('#nav-tasks').click()
        page.evaluate("""() => {
          const api=window.pywebview.api,invoke=api.invoke;
          window.starts=[];
          api.invoke=async(action,payload)=>{
            if(action==='choose_incremental')return {result:{token:'old',name:'旧记录',updated_at:'2026-12-10',
              count:12,batch:0,choices:[{direction:'before',added:6,changed:1,remote:false,legacy:true}]}};
            if(action==='start_incremental'){
              window.starts.push(payload);
              return {error:'快照已变化，请重新核对'};
            }
            return invoke(action,payload);
          };
        }""")
        dialog = page.get_by_role('dialog', name='增量更新', exact=True)
        colors = []
        for dark in (False, True):
            if dark:
                page.get_by_title('切换亮暗', exact=True).click()
                page.wait_for_function("document.documentElement.classList.contains('dark')")
            page.get_by_role('button', name='增量', exact=True).click()
            expect(dialog.get_by_text('补更早的 6 条', exact=True)).to_be_visible()
            expect(dialog.get_by_text('请确认账号和会话内容无误')).to_be_visible()
            expect(dialog.get_by_role('group', name='补充范围', exact=True)).to_have_count(0)
            dialog.get_by_role('button', name='开始更新', exact=True).click()
            alert = dialog.get_by_role('alert')
            expect(alert).to_have_text('快照已变化，请重新核对')
            color = alert.evaluate("""el=>{
              const ctx=document.createElement('canvas').getContext('2d');
              ctx.fillStyle=getComputedStyle(el).color;ctx.fillRect(0,0,1,1);
              return [...ctx.getImageData(0,0,1,1).data].slice(0,3);
            }""")
            self.assertGreater(color[0], max(color[1:])+25)
            colors.append(color)
            dialog.get_by_role('button', name='取消', exact=True).click()
            expect(dialog).to_be_hidden()
        self.assertGreater(sum(colors[1]), sum(colors[0]))
        self.assertEqual(page.evaluate('window.starts'), [dict(token='old', direction='before')]*2)
        self.assertEqual(errors, [])

    def test_incremental_disconnected_does_not_open_folder_picker(self):
        page, errors = self.app()
        page.locator('#nav-tasks').click()
        page.evaluate("""() => {
          const api=window.pywebview.api, invoke=api.invoke;
          api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='state')response.result.library=null;
            return response;
          };
        }""")
        page.wait_for_function('() => window.__wce.state.library===null',timeout=6000)
        page.get_by_role('button', name='增量', exact=True).click()
        expect(page.locator('[data-qce-toaster]').get_by_text('请先连接原账号或打开聊天备份')).to_be_visible()
        expect(page.get_by_role('dialog', name='增量更新', exact=True)).to_have_count(0)
        self.assertNotIn('choose_incremental', page.evaluate('window.__calls'))
        self.assertEqual(errors, [])

    def test_task_multiselect_exits_when_no_removable_records_remain(self):
        finished = dict(id='finished', kind='export', category='sessions', title='已完成任务', status='completed')
        running = dict(id='running', kind='export', category='sessions', title='进行中的任务', status='running')
        for remaining, action in (([], '清空'), ([running], '清空'), ([], '删除所选')):
            with self.subTest(action=action, remaining=bool(remaining)):
                page, errors = self.app(tasks=[finished, *remaining])
                page.locator('#nav-tasks').click()
                page.get_by_role('button', name='多选', exact=True).click()
                expect(page.get_by_role('button', name='取消多选', exact=True)).to_be_enabled()
                if action == '删除所选':
                    page.get_by_role('checkbox', name='全选', exact=True).click()
                page.get_by_role('button', name=action, exact=True).click()
                confirmation = page.get_by_role('dialog', name='清空全部任务记录' if action == '清空' else '删除所选任务记录', exact=True)
                confirmation.get_by_role('button', name='确认清理', exact=True).click()
                expect(confirmation).to_be_hidden()
                expect(page.get_by_role('button', name='多选', exact=True)).to_be_disabled(timeout=2000)
                expect(page.get_by_role('button', name='删除所选', exact=True)).to_be_hidden()
                if remaining:
                    expect(page.get_by_text(running['title'], exact=True)).to_be_visible()
                else:
                    expect(page.get_by_text('暂无任务记录', exact=True)).to_be_visible()
                self.assertEqual(errors, [])

    def test_task_file_details_are_visible_beyond_the_overview_list(self):
        tasks = [
            dict(id=f'export-{index}', kind='export', category='sessions',
                 title=f'导出记录 {index}', status='completed', format='html')
            for index in range(5)
        ]
        tasks[-1]['size_info'] = dict(
            bytes=8 * 1024**2, source_db_bytes=64 * 1024**2,
            resources=dict(image=1024, video=1024, audio=1024, file=1024, original=1024),
        )
        page, errors = self.app(viewport={'width': 1080, 'height': 900}, tasks=tasks)
        trigger = page.get_by_role('button', name='8.0 MB', exact=True)
        details = page.get_by_role('dialog', name='资源文件详情')
        note = details.get_by_text('源数据库包含其他会话', exact=False)
        note_receives_pointer = """line => {
          const rect = line.getBoundingClientRect();
          return line.contains(document.elementFromPoint(
            rect.left + rect.width / 2, rect.top + rect.height / 2
          ));
        }"""

        trigger.click()
        page.locator('[role="dialog"][data-side="bottom"]').wait_for()
        self.assertGreater(note.bounding_box()['y'], trigger.bounding_box()['y'])
        self.assertTrue(note.evaluate(note_receives_pointer))
        page.keyboard.press('Escape')
        details.wait_for(state='hidden')
        expect(trigger).to_be_focused()

        page.set_viewport_size({'width': 1080, 'height': 680})
        trigger.press('Enter')
        page.locator('[role="dialog"][data-side="top"]').wait_for()
        self.assertTrue(note.evaluate(note_receives_pointer))
        page.locator('#nav-tasks').click()
        details.wait_for(state='hidden')
        trigger.click()
        details.get_by_text('当前账号源数据库总量 64.0 MB', exact=True).wait_for()
        self.assertTrue(note.evaluate(note_receives_pointer))
        self.assertEqual(errors, [])

    def test_export_completion_opens_the_task_folder_and_links_to_the_project(self):
        old = dict(id='historical',kind='export',category='sessions',title='上一次运行的导出',status='completed')
        page, errors = self.app(tasks=[old])
        toaster = page.locator('[data-qce-toaster]')
        completed = toaster.get_by_text('导出完成',exact=True)
        self.assertEqual(completed.count(),0)
        page.evaluate("""window.__fixtureTasks.unshift({
            id:'fresh-download', kind:'export', category:'favorites', title:'刚完成的收藏', status:'completed'
        })""")
        completed.wait_for()
        self.assertEqual(completed.count(),1)
        self.assertIn('blur(5px)', toaster.locator('.toast-glass').evaluate('card=>getComputedStyle(card).backdropFilter'))
        self.assertEqual(completed.evaluate('title=>getComputedStyle(title).filter'), 'none')
        self.assertEqual(toaster.get_by_text('刚完成的收藏',exact=True).count(),0)
        self.assertEqual(toaster.get_by_text('上一次运行的导出',exact=True).count(),0)
        star = toaster.get_by_role('link',name='去 GitHub 给 Moect 点 Star',exact=True)
        expect(toaster).to_have_css('width', '328px')
        description = toaster.locator('p').filter(has_text='如果 Moect 帮你省了点时间')
        self.assertTrue(description.evaluate('''async node => {
          await document.fonts.ready;
          return node.offsetHeight <= parseFloat(getComputedStyle(node).lineHeight) + 1;
        }'''))
        star.click()
        page.wait_for_function("window.__exportActions.some(({action,payload})=>action==='source'&&payload.name==='project')")
        action = toaster.get_by_role('button',name='打开文件位置',exact=True)
        action.click()
        page.wait_for_function("window.__exportActions.some(({action,payload})=>action==='open_task_folder'&&payload.id==='fresh-download')")
        action.wait_for(state='hidden')
        page.evaluate("""window.__fixtureTasks.unshift({
            id:'second',kind:'export',category:'sessions',title:'另一次导出',status:'completed'
        })""")
        completed.wait_for()
        self.assertEqual(toaster.get_by_text('另一次导出',exact=True).count(),0)
        toaster.get_by_role('button',name='关闭',exact=True).click()
        completed.wait_for(state='hidden')
        self.assertEqual(errors,[])

    def test_sqlite_task_progress_completion_actions_and_history_cleanup(self):
        previous = dict(id='old-sqlite', kind='export', format='sqlite', category='sessions',
                        title='已有 SQLite 归档', status='completed')
        page, errors = self.app(tasks=[previous])
        page.locator('#nav-tasks').click()
        page.locator('[aria-label="任务分类"]').get_by_role('button', name='会话', exact=True).click()
        toaster = page.locator('[data-qce-toaster]')
        expect(toaster.get_by_text('导出完成', exact=True)).to_have_count(0)
        page.evaluate("""() => {
          const api=window.pywebview.api, invoke=api.invoke;
          window.__sqliteBatch={id:'sqlite-batch',kind:'export',category:'sessions',format:'sqlite',
            status:'running',progress:30,title:'批量 SQLite 归档',session_total:3,has_session_progress:true};
          window.__fixtureTasks.unshift(window.__sqliteBatch);
          api.invoke=async(action,payload)=>{
            if(action==='task_session_progress'){
              const rows=window.__sqliteBatch.status==='running'?
                [{name:'合成群聊',status:'running',scanned:30,total:100,count:3}]:
                [{name:'合成群聊',status:'completed',scanned:100,total:100,count:7},
                 {name:'无结果的会话',status:'no_match',scanned:10,total:10,count:0},
                 {name:'失败的会话',status:'failed',scanned:0,total:5,count:0}];
              return {result:{rows,total:rows.length,limit:40}};
            }
            return invoke(action,payload);
          };
        }""")
        toggle = page.get_by_role('button', name='批量 SQLite 归档', exact=True)
        toggle.click()
        progress = page.get_by_role('progressbar', name='合成群聊的导出进度', exact=True)
        expect(progress).to_have_attribute('aria-valuenow', '30')
        page.evaluate("""Object.assign(window.__sqliteBatch,{
          status:'completed',progress:100,count:7,session_exported:1,session_failed:1,compressed:true,encrypted:true,
          detail:'已保存 1 个会话，共 7 条消息，1 个会话无匹配消息，1 个会话未导出',
          size_info:{bytes:2048,archive_bytes:1024,source_db_bytes:4096,resources:{audio:128}}
        })""")
        detail = page.get_by_role('list', name='各会话导出进度', exact=True)
        expect(detail.get_by_text('无匹配消息', exact=True)).to_be_visible()
        expect(detail.get_by_text('已导出 7 条', exact=True)).to_be_visible()
        expect(detail.get_by_role('progressbar', name='无结果的会话的导出进度')).to_have_attribute('aria-valuenow', '100')
        archive = page.get_by_role('button', name='打开压缩包', exact=True)
        archive.click()
        page.wait_for_function("window.__exportActions.some(x=>x.action==='open_export'&&x.payload.id==='sqlite-batch')")
        expect(toaster.get_by_text('部分会话未导出', exact=True)).to_be_visible()
        expect(toaster.get_by_text('导出完成', exact=True)).to_have_count(0)
        expect(toaster.get_by_text('批量 SQLite 归档', exact=True)).to_have_count(0)
        toaster.get_by_role('button', name='打开文件位置', exact=True).click()
        page.wait_for_function("window.__exportActions.some(x=>x.action==='open_task_folder'&&x.payload.id==='sqlite-batch')")
        expect(toaster.get_by_text('部分会话未导出', exact=True)).to_be_hidden()

        page.evaluate("""window.__fixtureTasks.unshift({id:'new-sqlite',kind:'export',category:'sessions',
          format:'sqlite',status:'completed',title:'新 SQLite 归档',count:3})""")
        expect(page.get_by_role('button', name='打开归档文件夹', exact=True)).to_have_count(2)
        expect(toaster.get_by_text('导出完成', exact=True)).to_have_count(1)
        page.get_by_role('button', name='清空', exact=True).click()
        dialog = page.get_by_role('dialog', name='清空会话任务记录', exact=True)
        dialog.get_by_role('button', name='确认清理', exact=True).click()
        expect(page.get_by_text('这个分类暂无任务记录', exact=True)).to_be_visible()
        expect(toaster.get_by_text('导出完成', exact=True)).to_have_count(0)
        expect(toaster.get_by_role('button', name='打开文件位置', exact=True)).to_have_count(0)
        self.assertEqual(errors, [])

    def test_sqlite_completion_appears_when_the_tutorial_closes(self):
        page, errors = self.app()
        page.locator('#nav-settings').click()
        page.get_by_role('button', name='重新播放入门教程', exact=True).click()
        tutorial = page.locator('.app-onboarding')
        expect(tutorial).to_be_visible()
        toaster = page.locator('[data-qce-toaster]')
        expect(toaster).to_have_count(0)
        page.evaluate("""window.__fixtureTasks.unshift({id:'sqlite-during-guide',kind:'export',category:'sessions',
          format:'sqlite',status:'completed',title:'教程期间完成的归档',count:3})""")
        page.wait_for_function("() => window.__wce.state.tasks.some(task=>task.id==='sqlite-during-guide')")
        expect(toaster).to_have_count(0)
        tutorial.locator('.onboarding-skip').click()
        expect(tutorial).to_be_hidden()
        expect(toaster.get_by_text('导出完成', exact=True)).to_have_count(1)
        self.assertEqual(errors, [])

    def test_glass_notifications_overlap_until_hovered(self):
        page, errors = self.app()
        page.evaluate("""window.__fixtureTasks.unshift(...['first','second'].map(id=>({
          id,kind:'export',category:'sessions',title:'Synthetic export',status:'completed'
        })))""")
        cards = page.locator('[data-qce-toaster] .toast-glass')
        page.wait_for_function("""() => {
          const [front, back] = document.querySelectorAll('.toast-glass');
          if (!front || !back) return false;
          const a = front.getBoundingClientRect(), b = back.getBoundingClientRect();
          const frontStyle = getComputedStyle(front);
          const style = getComputedStyle(back);
          return front.hasAttribute('data-stack-front') && frontStyle.backdropFilter.includes('blur(3px)') &&
                 frontStyle.getPropertyValue('--toast-glass-density').trim()==='75%' &&
                 style.visibility==='visible' && style.backdropFilter.includes('blur(5px)') &&
                 b.top<a.top && b.bottom>a.top;
        }""")
        cards.first.hover()
        page.wait_for_function("""() => {
          const [front, back] = document.querySelectorAll('.toast-glass');
          return !front.hasAttribute('data-stack-front') && getComputedStyle(front).backdropFilter.includes('blur(5px)') &&
                 back.getBoundingClientRect().bottom < front.getBoundingClientRect().top;
        }""")
        self.assertEqual(cards.evaluate_all('nodes => nodes.map(node => node.offsetWidth)'), [328, 328])
        self.assertEqual(errors, [])

    def test_export_waits_for_preferences_before_enabling_start(self):
        page, errors = self.app()
        page.evaluate('''()=>{
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action,payload={})=>{
            if(action==='archive_preferences'&&!Object.keys(payload).length)
              await new Promise(resolve=>{window.__releaseArchivePreferences=resolve});
            return invoke(action,payload);
          };
        }''')
        page.evaluate("window.__wce.chooseItems(['friend'])")
        button=page.get_by_role('button',name='开始批量导出',exact=True)
        button.wait_for()
        self.assertTrue(button.is_disabled())
        self.assertEqual(page.evaluate('window.__payloads'),[])
        page.wait_for_function('typeof window.__releaseArchivePreferences==="function"')
        page.evaluate('window.__releaseArchivePreferences()')
        page.wait_for_function('()=>Array.from(document.querySelectorAll("button")).some(b=>b.textContent==="开始批量导出"&&!b.disabled)')
        page.get_by_role('button', name='最近 3 个月', exact=True).click()
        button.click()
        page.wait_for_function('window.__payloads.length===1')
        self.assertEqual(page.evaluate('window.__payloads[0].timeRange'), 'recent')
        self.assertEqual(page.evaluate('window.__payloads[0].start'), '')
        self.assertEqual(errors,[])

    def test_custom_export_range_opens_calendar_in_one_click(self):
        page, errors = self.app()
        page.evaluate("window.__wce.chooseItems(['friend'])")
        options = page.get_by_role('dialog', name='批量导出聊天记录')
        calendar = page.get_by_role('dialog', name='选择时间范围（北京时间）')
        custom = options.get_by_role('button', name='自定义', exact=True)
        recent = options.get_by_role('button', name='最近 3 个月', exact=True)
        recent.click()
        custom.click()
        calendar.wait_for()
        self.assertEqual(options.get_by_role('button', name='选择时间范围', exact=True).count(), 0)
        calendar.get_by_role('button', name='选择年份').click()
        year_menu = calendar.get_by_role('listbox', name='选择年份')
        year_menu.wait_for()
        page.keyboard.press('Escape')
        year_menu.wait_for(state='hidden')
        expect(calendar).to_be_visible()
        calendar.get_by_role('button', name='回到今天').click()
        page.keyboard.press('Escape')
        calendar.wait_for(state='hidden')
        expect(recent).to_have_attribute('aria-pressed', 'true')
        expect(custom).to_be_focused()

        custom.press('Enter')
        calendar.wait_for()
        days = calendar.locator('.day')
        first, last = days.nth(4), days.nth(10)
        start, end = first.get_attribute('aria-label'), last.get_attribute('aria-label')
        first.click()
        last.click()
        calendar.get_by_role('button', name='应用并确定').click()
        expect(custom).to_have_attribute('aria-pressed', 'true')
        expect(custom).to_be_focused()
        expect(options.get_by_text(f'{start} 00:00 至 {end} 23:59', exact=True)).to_be_visible()

        custom.click()
        expect(calendar.locator('.day.edge')).to_have_count(2)
        calendar.get_by_role('button', name='取消', exact=True).click()
        expect(custom).to_have_attribute('aria-pressed', 'true')
        options.get_by_role('button', name='开始批量导出', exact=True).click()
        page.wait_for_function('window.__payloads.length===1')
        payload = page.evaluate('window.__payloads[0]')
        self.assertEqual((payload['timeRange'], payload['start'], payload['end']),
                         ('custom', f'{start}T00:00', f'{end}T23:59'))
        self.assertEqual(errors, [])

    def test_storage_limit_defaults_unlimited_and_remembers_keyboard_changes(self):
        page,errors = self.app()
        page.evaluate("window.__wce.setTab('settings')")
        slider = page.get_by_role('slider',name='缓存占用上限',exact=True)
        slider.wait_for()
        self.assertEqual(slider.input_value(),'5')
        self.assertEqual(slider.get_attribute('aria-valuetext'),'不限制')
        slider.scroll_into_view_if_needed()
        idle = slider.screenshot()
        bounds = slider.bounding_box()
        page.mouse.move(bounds['x'] + bounds['width'] - 8, bounds['y'] + bounds['height'] / 2)
        self.assertEqual(slider.screenshot(), idle)
        page.mouse.down()
        try:
            self.assertEqual(slider.screenshot(), idle)
        finally:
            page.mouse.up()
        slider.focus();slider.press('Home');slider.press('ArrowRight');slider.press('ArrowRight')
        page.wait_for_function('window.__wce.state.storage_limit_gb===5')
        page.evaluate("window.__wce.setTab('about')")
        self.assertEqual(page.get_by_text('GPL-3.0 衍生软件。',exact=True).count(),0)
        page.evaluate("window.__wce.setTab('settings')")
        self.assertEqual(slider.input_value(),'2')
        self.assertEqual(slider.get_attribute('aria-valuetext'),'5 GB')
        page.get_by_role('button',name='不再显示此说明',exact=True).click()
        page.wait_for_function('window.__wce.state.storage_limit_help_hidden===true')
        self.assertEqual(page.get_by_text('下次启动 10 秒后检查',exact=False).count(),0)
        page.evaluate("window.__wce.setTab('about')")
        page.evaluate("window.__wce.setTab('settings')")
        self.assertEqual(page.get_by_role('button',name='不再显示此说明',exact=True).count(),0)
        self.assertEqual(slider.get_attribute('aria-valuetext'),'5 GB')
        self.assertEqual(errors,[])

    def test_exported_game_images_have_no_caption_and_missing_images_keep_result(self):
        from wx4.game_emojis import result as game_result
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with closing(Archive(fixture(root/'db',count=3))) as archive:
                messages = list(archive.messages(SESSION))
                for index,(kind,value) in enumerate([('dice',6),('rps',3),('dice',1)]):
                    game=game_result(kind,value)
                    messages[index].update(kind='emoji',text='['+game['label']+']',extra={'game_emoji':game},
                        resources=[{'kind':'image','status':'available','path':'game.png'}] if index<2 else [])
                output=root/'output';output.mkdir()
                with patch.object(archive,'messages',return_value=iter(messages)),patch.object(ResourceStore,'enrich',side_effect=lambda message:dict(message)):
                    exported=export_session(archive,archive.sessions()[0],{'format':'html','includeAvatars':False},output,ASSETS,lambda _:None,lambda:None)
                (Path(exported['path']).parent/'game.png').write_bytes(PNG)
            context=self.browser.new_context()
            try:
                page=context.new_page();errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                page.goto(Path(exported['path']).as_uri());page.wait_for_function('!reading && total===3')
                self.assertEqual(page.locator('#messages img.emoji').count(),2)
                text=page.locator('#messages').inner_text()
                self.assertNotIn('[骰子：6 点]',text);self.assertNotIn('[猜拳：布]',text)
                self.assertIn('[骰子：1 点]',text)
                self.assertEqual(errors,[])
            finally:
                context.close()

    def test_exported_flac_plays_inline_and_video_placeholder_is_hidden(self):
        import sqlite3
        import subprocess
        import imageio_ffmpeg
        from tests.test_resources import media_fixture
        from core.service import Service

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = media_fixture(root)
            library['storage_root'] = str(root/'state')
            flac = root/'account/msg/file/example.flac'
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-loglevel', 'error',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                            '-c:a', 'flac', str(flac)], check=True)
            table = 'Msg_' + hashlib.md5(SESSION.encode()).hexdigest()
            with closing(sqlite3.connect(root/'db/message/message_0.db')) as con, con:
                con.execute(f'UPDATE "{table}" SET message_content=? WHERE local_id=14',
                            ('<msg><appmsg><type>6</type><title>example.flac</title></appmsg></msg>',))
            service = Service(ASSETS, root/'state')
            try:
                service.library = library
                media = service.preview_media({'session': SESSION, 'shard': 0, 'local_id': 14, 'server_id': '14'})
                self.assertEqual(media['kind'], 'audio')
                self.assertTrue(media['url'].startswith('data:audio/flac;base64,'))
                self.assertEqual(base64.b64decode(media['url'].split(',', 1)[1]), flac.read_bytes())
            finally:
                service.shutdown()

            output = root/'output';output.mkdir()
            with closing(Archive(library)) as archive:
                result = export_session(archive, archive.sessions()[0], {'format': 'html'}, output, ASSETS,
                                        lambda _: None, lambda: None)
            page = self.browser.new_page()
            try:
                page.goto(Path(result['path']).as_uri())
                audio = page.locator('#messages audio')
                self.assertTrue(audio.evaluate('audio => audio.controls'))
                audio.evaluate("""async audio => {
                    audio.muted = true;
                    await audio.play();
                }""")
                page.wait_for_function("() => document.querySelector('#messages audio')?.currentTime > 0.05")
                self.assertEqual(page.locator('#messages video').count(), 1)
                self.assertNotIn('[视频]', page.locator('#messages').inner_text())
            finally:
                page.close()

    def test_reply_preview_renders_body_once_and_keeps_distinct_titles_and_quoted_text(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='qce_preview'){
              const template=response.result.messages[0];
              const rows=[
                {text:'独立回复正文',title:'独立回复正文',reply:{sender:'引用者',text:'被引用的原文'}},
                {text:'链接说明',title:'独立链接标题'},
                {text:'原样重复\\n原样重复'},
                {text:'相同文字',title:'相同文字',reply:{sender:'引用者',text:'相同文字'}},
                {text:'https://example.com/quoted',title:'https://example.com/quoted',reply:{sender:'引用者',text:'网址原文'}},
              ];
              response.result.messages=rows.map(({text,...richContent},index)=>({...template,
                msgId:String(index),richContent,elements:[{textElement:{content:text}}]}));
              response.result.totalCount=rows.length;
            }
            return response;
          };
        }''')
        page.evaluate("window.__wce.showPreview('friend')")
        page.get_by_text('被引用的原文',exact=False).wait_for()
        self.assertEqual(page.get_by_text('独立回复正文',exact=True).count(),1)
        self.assertEqual(page.get_by_text('引用者：被引用的原文',exact=True).count(),1)
        self.assertEqual(page.get_by_text('链接说明',exact=True).count(),1)
        self.assertEqual(page.get_by_text('独立链接标题',exact=True).count(),1)
        self.assertEqual(page.get_by_text('原样重复\n原样重复',exact=True).count(),1)
        self.assertEqual(page.get_by_text('相同文字',exact=True).count(),1)
        self.assertEqual(page.get_by_text('引用者：相同文字',exact=True).count(),1)
        self.assertEqual(page.get_by_role('link',name='https://example.com/quoted',exact=True).count(),1)
        self.assertEqual(errors,[])

    def test_theme_icon_loops_on_hover_and_keyboard_focus_and_respects_reduced_motion(self):
        page, errors = self.app()
        page.emulate_media(reduced_motion='no-preference')
        button=page.get_by_title('切换亮暗',exact=True)
        box=button.bounding_box()
        self.assertEqual(page.evaluate('document.querySelector(".theme-icon-loop").getBoundingClientRect().width'),16)
        self.assertEqual(page.locator('.theme-toggle-icon').get_attribute('aria-hidden'),'true')
        button.hover()
        page.wait_for_function('() => getComputedStyle(document.querySelector(".theme-icon-loop")).opacity==="1"')
        names=page.evaluate('document.getAnimations().map(animation=>animation.animationName)')
        self.assertIn('moect-sun-turn',names)
        self.assertEqual(page.evaluate('window.__calls.filter(action=>action==="settings").length'),0)
        page.mouse.move(400,0)
        page.wait_for_function('() => getComputedStyle(document.querySelector(".theme-icon-static")).opacity==="1"')
        self.assertNotIn('moect-sun-turn',page.evaluate('document.getAnimations().map(animation=>animation.animationName)'))
        button.focus();page.keyboard.press('Tab');page.keyboard.press('Shift+Tab')
        page.wait_for_function('() => document.querySelector(".sidebar-theme-shortcut").matches(":focus-visible")')
        self.assertIn('moect-sun-turn',page.evaluate('document.getAnimations().map(animation=>animation.animationName)'))
        page.emulate_media(reduced_motion='reduce')
        button.click()
        page.wait_for_function('() => document.querySelector(".theme-toggle-icon").dataset.mode==="dark" && !document.querySelector(".sidebar-theme-shortcut").disabled')
        page.emulate_media(reduced_motion='no-preference')
        names=page.evaluate('document.getAnimations().map(animation=>animation.animationName)')
        self.assertIn('moect-moon-sway',names)
        self.assertEqual(names.count('moect-star-twinkle'),2)
        self.assertEqual(button.bounding_box(),box)
        page.emulate_media(reduced_motion='reduce')
        self.assertFalse(any(name and name.startswith('moect-') for name in page.evaluate('document.getAnimations().map(animation=>animation.animationName)')))
        self.assertEqual(errors,[])

    def test_sidebar_shortcuts_share_hover_style_equal_spacing_and_keep_online_actions(self):
        page, errors = self.app()
        selectors=['.online-update-shortcut','.online-notice-shortcut','.sidebar-theme-shortcut']
        for dark in (False,True):
            if dark:
                page.emulate_media(reduced_motion='reduce')
                page.get_by_title('切换亮暗',exact=True).click()
                page.wait_for_function('() => document.documentElement.classList.contains("dark") && !document.querySelector(".sidebar-theme-shortcut").disabled')
            boxes=[page.locator(selector).bounding_box() for selector in selectors]
            for box in boxes:
                self.assertEqual((box['width'],box['height']),(36,36))
                self.assertEqual(box['y'],boxes[0]['y'])
            self.assertAlmostEqual(boxes[1]['x']-boxes[0]['x'],boxes[2]['x']-boxes[1]['x'],delta=1)
            page.emulate_media(reduced_motion='no-preference')
            hover_styles=[]
            for selector, animation in zip(selectors,['moect-download-nudge','moect-announcement-sway','moect-moon-sway' if dark else 'moect-sun-turn']):
                page.locator(selector).hover()
                # Wait for the shared .2s surface transition, independent of the
                # continuously moving glyph inside each fixed-size button.
                page.wait_for_timeout(250)
                hover_styles.append(page.locator(selector).evaluate('element => {const style=getComputedStyle(element);return [style.backgroundColor,style.color,style.boxShadow,style.borderRadius]}'))
                self.assertIn(animation,page.evaluate('document.getAnimations().map(animation=>animation.animationName)'))
            self.assertEqual(hover_styles[0],hover_styles[1])
            self.assertEqual(hover_styles[1],hover_styles[2])
            page.emulate_media(reduced_motion='reduce')
            self.assertFalse(any(name and name.startswith('moect-') for name in page.evaluate('document.getAnimations().map(animation=>animation.animationName)')))
        page.get_by_role('button',name='检查更新',exact=True).click()
        page.get_by_role('dialog',name='软件更新',exact=True).wait_for()
        page.get_by_role('button',name='关闭',exact=True).click()
        page.get_by_role('dialog',name='软件更新',exact=True).wait_for(state='hidden')
        page.get_by_role('button',name='公告',exact=True).click()
        page.get_by_role('dialog',name='Moect 公告',exact=True).wait_for()
        self.assertEqual(errors,[])

    def test_theme_reveal_covers_both_directions_from_each_control_at_multiple_dpi(self):
        for viewport, dpi in [({'width':1062,'height':800},1), ({'width':1440,'height':900},1.5),
                              ({'width':1062,'height':800},2)]:
            with self.subTest(viewport=viewport,dpi=dpi):
                page, errors = self.app(viewport=viewport,device_scale_factor=dpi)
                page.emulate_media(reduced_motion='no-preference')
                page.evaluate('''() => {
                  const start=document.startViewTransition.bind(document);
                  window.__transitionCount=0;
                  document.startViewTransition=callback=>{
                    window.__transitionCount++;
                    const transition=start(callback);
                    transition.ready.then(()=>{
                      const animation=document.getAnimations().find(item=>item.animationName==='moect-theme-reveal');
                      animation.pause();animation.currentTime=540;window.__revealAnimation=animation;
                    },()=>{});
                    return transition;
                  };
                }''')
                for control, dark in [('切换亮暗',True), ('切换到浅色',False)]:
                    if not dark:
                        page.evaluate("window.__wce.setTab('settings')")
                        button=page.get_by_role('button',name=control,exact=True)
                    else:
                        button=page.get_by_title(control,exact=True)
                    # The settings button changes its accessible name on commit.
                    button=button.element_handle()
                    button.scroll_into_view_if_needed()
                    box=button.bounding_box()
                    old_scene=Image.open(io.BytesIO(page.screenshot()))
                    button.click()
                    page.wait_for_function('() => window.__revealAnimation?.playState==="paused" && document.documentElement.dataset.themeReveal==="active"')
                    details=page.evaluate('''() => {
                      const root=document.documentElement,style=getComputedStyle(root);
                      return {x:parseFloat(style.getPropertyValue('--theme-reveal-x')),
                        y:parseFloat(style.getPropertyValue('--theme-reveal-y')),
                        radius:parseFloat(style.getPropertyValue('--theme-reveal-radius')),
                        clip:getComputedStyle(root,'::view-transition-new(root)').clipPath,
                        newColor:getComputedStyle(document.body).backgroundColor,
                        dark:root.classList.contains('dark')};
                    }''')
                    self.assertAlmostEqual(details['x'],box['x']+box['width']/2,delta=1)
                    self.assertAlmostEqual(details['y'],box['y']+box['height']/2,delta=1)
                    self.assertEqual(details['dark'],dark)
                    self.assertIn('circle(',details['clip'])
                    corners=[(3,3),(3,viewport['height']-3),(viewport['width']-3,3),
                             (viewport['width']-3,viewport['height']-3)]
                    snapshot=Image.open(io.BytesIO(page.screenshot()))
                    clip_radius=float(re.match(r'circle\(([\d.]+)',details['clip']).group(1))
                    self.assertAlmostEqual(clip_radius/details['radius'],.5,delta=.001)
                    easing=page.evaluate('''() => {
                      const animation=window.__revealAnimation,root=document.documentElement;
                      const radius=()=>parseFloat(getComputedStyle(root,'::view-transition-new(root)').clipPath.slice(7));
                      animation.currentTime=270;const quarter=radius();
                      animation.currentTime=810;const threeQuarter=radius();
                      animation.currentTime=540;
                      return {quarter,threeQuarter,duration:animation.effect.getTiming().duration};
                    }''')
                    self.assertEqual(easing['duration'],1080)
                    self.assertAlmostEqual(easing['quarter']/details['radius'],.0625,delta=.001)
                    self.assertAlmostEqual(easing['threeQuarter']/details['radius'],.9375,delta=.001)
                    # A centered settings control can reach no corner at 50%.
                    # Edge midpoints still verify both old and new root textures.
                    samples=corners+[(3,viewport['height']//2),(viewport['width']//2,3),
                                     (viewport['width']-3,viewport['height']//2),(viewport['width']//2,viewport['height']-3)]
                    inside_count=sum(math.hypot(x-details['x'],y-details['y']) < clip_radius for x,y in samples)
                    self.assertGreater(inside_count,0)
                    self.assertLess(inside_count,len(samples))
                    self.assertGreaterEqual(details['radius'],max(math.hypot(x-details['x'],y-details['y']) for x,y in corners))
                    self.assertTrue(button.is_disabled())
                    before=page.evaluate('window.__calls.filter(action=>action==="settings").length')
                    button.dispatch_event('click')
                    self.assertEqual(page.evaluate('window.__calls.filter(action=>action==="settings").length'),before)
                    page.evaluate('window.__revealAnimation.finish();window.__revealAnimation=null')
                    page.wait_for_function('() => !document.documentElement.dataset.themeReveal')
                    new_scene=Image.open(io.BytesIO(page.screenshot()))
                    for x,y in samples:
                        pixel=(round(x*dpi),round(y*dpi))
                        inside=math.hypot(x-details['x'],y-details['y']) < clip_radius
                        expected=(new_scene if inside else old_scene).getpixel(pixel)[:3]
                        self.assertEqual(snapshot.getpixel(pixel)[:3],expected)
                    page.wait_for_function('() => !document.documentElement.dataset.themeReveal')
                    self.assertTrue(button.is_enabled())
                    self.assertEqual(page.evaluate('document.documentElement.style.getPropertyValue("--theme-reveal-radius")'),'')
                self.assertEqual(page.evaluate('window.__transitionCount'),2)
                self.assertEqual(errors,[])

    def test_theme_reveal_falls_back_and_recovers_from_capture_or_save_failure(self):
        for mode in ('reduced','unsupported','capture_failed','skipped','save_failed'):
            with self.subTest(mode=mode):
                page, errors = self.app()
                if mode!='reduced':
                    page.emulate_media(reduced_motion='no-preference')
                if mode=='unsupported':
                    page.evaluate('document.startViewTransition=undefined')
                elif mode=='capture_failed':
                    page.evaluate('() => {document.startViewTransition=()=>{throw new Error("Synthetic capture failure")}}')
                elif mode=='skipped':
                    page.evaluate('''() => {const start=document.startViewTransition.bind(document);
                      document.startViewTransition=callback=>{const transition=start(callback);transition.skipTransition();return transition};}''')
                elif mode=='save_failed':
                    page.evaluate('''() => {const invoke=window.pywebview.api.invoke;
                      window.pywebview.api.invoke=(action,payload)=>action==='settings'
                        ? Promise.reject(new Error('Synthetic settings failure')):invoke(action,payload);}''')
                button=page.get_by_title('切换亮暗',exact=True)
                button.click()
                page.wait_for_function('() => !document.querySelector(".sidebar-theme-shortcut").disabled')
                self.assertEqual(page.evaluate('document.documentElement.classList.contains("dark")'),mode!='save_failed')
                self.assertEqual(page.evaluate('document.documentElement.dataset.themeReveal'),None)
                self.assertEqual(errors,[])

    def test_theme_reveal_skips_on_resize_and_ignores_delayed_poll_appearance(self):
        page, errors = self.app()
        page.emulate_media(reduced_motion='no-preference')
        page.evaluate('''async() => {
          const invoke=window.pywebview.api.invoke,old=await invoke('state');
          const start=document.startViewTransition.bind(document);
          document.startViewTransition=callback=>{
            const transition=start(callback);
            transition.ready.then(()=>{
              const animation=document.getAnimations().find(item=>item.animationName==='moect-theme-reveal');
              animation.pause();window.__revealPaused=true;
            },()=>{});
            return transition;
          };
          window.__stalePolls=0;
          window.pywebview.api.invoke=(action,payload)=>{
            if(action==='state'){window.__stalePolls++;return Promise.resolve(structuredClone(old))}
            return invoke(action,payload);
          };
        }''')
        page.get_by_title('切换亮暗',exact=True).click()
        page.wait_for_function('() => window.__revealPaused===true')
        page.set_viewport_size({'width':1200,'height':850})
        page.wait_for_function('() => !document.documentElement.dataset.themeReveal')
        # The intercepted poll deliberately returns the pre-switch theme.
        page.wait_for_function('() => window.__stalePolls>0')
        self.assertEqual(page.evaluate('window.__wce.state.theme'),'dark')
        self.assertTrue(page.evaluate('document.documentElement.classList.contains("dark")'))
        self.assertTrue(page.get_by_title('切换亮暗',exact=True).is_enabled())
        self.assertEqual(errors,[])

    def test_delayed_theme_save_preserves_newer_task_state_and_defers_visual_commit(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='settings'){
              await new Promise(resolve=>{window.__finishSettings=resolve});
            }else if(action==='state' && window.__finishSettings){
              response.result.library.name='Latest library';
              response.result.tasks=[{id:'latest-task',kind:'export',status:'queued',title:'Synthetic task'}];
            }
            return response;
          };
        }''')
        page.get_by_title('切换亮暗',exact=True).click()
        page.wait_for_function('() => window.__wce.state.tasks.some(task=>task.id==="latest-task")')
        self.assertEqual(page.evaluate('window.__wce.state.theme'),'light')
        self.assertFalse(page.evaluate('document.documentElement.classList.contains("dark")'))
        page.evaluate('window.__finishSettings()')
        page.wait_for_function('() => !document.querySelector(".sidebar-theme-shortcut").disabled')
        self.assertEqual(page.evaluate('window.__wce.state.theme'),'dark')
        self.assertEqual(page.evaluate('window.__wce.state.library.name'),'Latest library')
        self.assertEqual(page.evaluate('window.__wce.state.tasks[0].id'),'latest-task')
        self.assertEqual(errors,[])

    def test_invalid_timestamp_and_failed_preference_save_keep_interface_usable(self):
        page, errors = self.app(invalid_timestamp=True)
        page.evaluate("window.__wce.chooseItems(['friend'])")
        page.get_by_role('switch', name='使用密码加密压缩包', exact=True).click()
        page.get_by_label('压缩包密码', exact=True).fill('Synthetic unsaved password')
        page.evaluate('window.__failPreferences=true')
        page.keyboard.press('Escape')
        page.get_by_role('dialog', name='批量导出聊天记录', exact=True).wait_for(state='hidden')
        page.evaluate("window.__wce.setTab('stickers')")
        page.get_by_role('button', name='更多设置', exact=True).click()
        dialog = page.get_by_role('dialog', name='更多设置', exact=True)
        dialog.get_by_label('压缩包密码', exact=True).fill('Synthetic retry')
        page.keyboard.press('Escape')
        dialog.wait_for(state='hidden')
        self.assertEqual(errors, [])

    def test_settings_sections_are_separate_cards_in_light_and_dark_modes(self):
        page, errors = self.app()
        page.evaluate("window.__wce.setTab('settings')")
        cards = page.locator('.settings-grid > section')
        self.assertEqual(cards.count(), 5)
        self.assertEqual(cards.locator('h3').all_text_contents(), ['导出位置','数据来源','外观','缓存与存储','使用帮助'])
        for dark in (False, True):
            if dark:
                page.get_by_role('button', name='切换到深色', exact=True).click()
                page.wait_for_function('() => document.documentElement.classList.contains("dark")')
            geometry = cards.evaluate_all('elements => elements.map(element => {const box=element.getBoundingClientRect(),style=getComputedStyle(element);return {top:box.top,left:box.left,right:box.right,bottom:box.bottom,border:parseFloat(style.borderTopWidth),radius:parseFloat(style.borderRadius)}})')
            for card in geometry:
                self.assertGreaterEqual(card['border'],1)
                self.assertGreaterEqual(card['radius'],16)
            self.assertAlmostEqual(geometry[0]['top'],geometry[1]['top'],delta=2)
            self.assertGreaterEqual(geometry[1]['left']-geometry[0]['right'],16)
        page.evaluate("window.__wce.setTab('stickers')")
        page.get_by_role('button', name='导出所选分类', exact=True).wait_for()
        self.assertEqual(page.get_by_text('把当前账号收藏的表情', exact=False).count(), 0)
        self.assertEqual(page.locator('p').filter(has_text='缩略图不会冒充原图').count(), 0)
        self.assertEqual(errors, [])

    def test_image_viewer_fits_shapes_preserves_mouse_anchor_and_supports_drag(self):
        context = self.browser.new_context(viewport={'width':1200, 'height':900})
        self.addCleanup(context.close)
        page = context.new_page();errors=[]
        page.on('pageerror', lambda error:errors.append(str(error)))
        links=[]
        for name, shape in [('portrait',(900,4000)),('landscape',(4000,900)),('small',(100,80))]:
            output=io.BytesIO();Image.new('RGB',shape,'#ab98da').save(output,format='PNG')
            uri='data:image/png;base64,'+base64.b64encode(output.getvalue()).decode()
            links.append('<a class="photo-link" href="'+uri+'"><img alt="'+name+'" src="'+uri+'" width="60" height="60"></a>')
        page.set_content('<style>*{box-sizing:border-box}body{margin:0}</style><main>'+''.join(links)+'</main>')
        page.add_script_tag(content=(ROOT/'ui/archive-media.js').read_text(encoding='utf-8')+'\nMoectMedia.mount(document.querySelector("main"));')
        page.get_by_alt_text('portrait', exact=True).click()
        dialog=page.get_by_role('dialog',name='图片预览',exact=True)
        image=dialog.get_by_alt_text('预览图片',exact=True)
        image.wait_for(state='visible')
        def geometry():
            return page.evaluate('() => {const image=document.querySelector(".moect-image-frame img"),frame=image.parentElement,bounds=frame.getBoundingClientRect(),box=image.getBoundingClientRect(),matrix=new DOMMatrix(getComputedStyle(image).transform);return {frame:{x:bounds.x,y:bounds.y,width:bounds.width,height:bounds.height},image:{x:box.x,y:box.y,width:box.width,height:box.height},scale:matrix.a,x:matrix.e,y:matrix.f}}')
        def assert_fitted():
            state=geometry();frame,box=state['frame'],state['image']
            self.assertGreaterEqual(box['x'],frame['x']+15)
            self.assertGreaterEqual(box['y'],frame['y']+15)
            self.assertLessEqual(box['x']+box['width'],frame['x']+frame['width']-15)
            self.assertLessEqual(box['y']+box['height'],frame['y']+frame['height']-15)
            return state
        before=assert_fitted()
        x=round(before['image']['x']+before['image']['width']*.7)
        y=round(before['image']['y']+before['image']['height']*.35)
        pixel=((x-before['frame']['x']-before['x'])/before['scale'],(y-before['frame']['y']-before['y'])/before['scale'])
        page.mouse.move(x,y);page.mouse.wheel(0,-160)
        page.wait_for_function('(scale) => new DOMMatrix(getComputedStyle(document.querySelector(".moect-image-frame img")).transform).a>scale',arg=before['scale'])
        zoomed=geometry()
        self.assertAlmostEqual((x-zoomed['frame']['x']-zoomed['x'])/zoomed['scale'],pixel[0],delta=.05)
        self.assertAlmostEqual((y-zoomed['frame']['y']-zoomed['y'])/zoomed['scale'],pixel[1],delta=.05)
        page.mouse.wheel(0,160)
        page.wait_for_function('(scale) => Math.abs(new DOMMatrix(getComputedStyle(document.querySelector(".moect-image-frame img")).transform).a-scale)<.00001',arg=before['scale'])
        restored=geometry()
        self.assertAlmostEqual(restored['x'],before['x'],delta=.1)
        self.assertAlmostEqual(restored['y'],before['y'],delta=.1)
        page.mouse.down();page.mouse.move(x+60,y+35);page.mouse.up()
        dragged=geometry()
        self.assertAlmostEqual(dragged['x']-restored['x'],60,delta=1)
        self.assertAlmostEqual(dragged['y']-restored['y'],35,delta=1)
        dialog.get_by_role('button',name='适应窗口',exact=True).click();assert_fitted()
        for width in (4000,100):
            dialog.get_by_role('button',name='下一张',exact=True).click()
            page.wait_for_function('(width) => {const image=document.querySelector(".moect-image-frame img");return !image.hidden&&image.naturalWidth===width}',arg=width)
            assert_fitted()
        page.set_viewport_size({'width':390,'height':760})
        page.wait_for_function('() => {const frame=document.querySelector(".moect-image-frame"),box=frame.firstElementChild.getBoundingClientRect(),bounds=frame.getBoundingClientRect();return frame.clientWidth<390&&box.x>=bounds.x+15&&box.right<=bounds.right-15}')
        assert_fitted()
        dialog.get_by_role('button',name='上一张',exact=True).click()
        dialog.get_by_role('button',name='上一张',exact=True).click()
        page.wait_for_function('() => {const image=document.querySelector(".moect-image-frame img");return !image.hidden&&image.naturalWidth===900}')
        assert_fitted()
        page.keyboard.press('Escape')
        dialog.wait_for(state='hidden')
        # Native dialog close cleanup is queued after the dialog becomes hidden.
        page.wait_for_function('!document.documentElement.classList.contains("moect-image-open")', timeout=1000)
        self.assertEqual(errors, [])

    def test_official_filter_excludes_normal_friends_and_supports_batch_selection(self):
        page, errors = self.app()
        page.evaluate("window.__wce.setTab('sessions')")
        page.get_by_role('button', name='全部 (4)', exact=True).click()
        page.get_by_role('menuitem', name='公众号 / 服务号 (1)', exact=True).click()
        page.get_by_role('button', name='预览会话 示例公众号').wait_for()
        self.assertEqual(page.get_by_role('button', name='预览会话 示例公众号').count(), 1)
        self.assertEqual(page.get_by_role('button', name='预览会话 普通好友').count(), 0)
        expect(page.get_by_role('button', name='清除', exact=True)).to_have_count(0)
        page.get_by_role('button', name='公众号 / 服务号 (1)', exact=True).click()
        page.get_by_role('menuitem', name='全部 (4)', exact=True).click()
        expect(page.get_by_role('button', name='预览会话 普通好友')).to_be_visible()
        search = page.get_by_placeholder('搜索会话名称、备注或 ID...')
        search.fill('示例公众号')
        expect(page.get_by_role('button', name='预览会话 普通好友')).to_have_count(0)
        expect(page.get_by_role('button', name='清除', exact=True)).to_have_count(0)
        search.clear()
        expect(page.get_by_role('button', name='预览会话 普通好友')).to_be_visible()
        self.assertEqual(errors, [])

    def test_sqlite_is_available_directly_in_the_chat_export(self):
        page, errors = self.app()
        export = page.get_by_role('dialog', name='批量导出聊天记录', exact=True)
        formats = export.get_by_role('group', name='导出格式', exact=True)
        page.locator('#nav-settings').click()
        expect(page.get_by_role('button', name='打开已有备份', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='更多导出格式', exact=True)).to_have_count(0)

        page.evaluate("""() => {
          const api = window.pywebview.api, invoke = api.invoke;
          api.invoke = async (action, payload) => {
            if (action === 'choose_output') {
              await new Promise(resolve => window.__finishOutputPicker = resolve);
              return invoke('settings', {export_dir:'D:/合成归档 #1'});
            }
            return invoke(action, payload);
          };
          window.__wce.chooseItems(['friend','sample@chatroom']);
        }""")
        sqlite = formats.get_by_role('button', name='SQLite', exact=True)
        expect(formats.get_by_role('button').last).to_have_text('SQLite')
        sqlite.click()
        expect(sqlite).to_have_attribute('aria-pressed', 'true')
        expect(export.get_by_text('在 Chatlog Web 导入 chatlog.db，再按文件夹关联媒体。', exact=True)).to_be_visible()
        export.get_by_role('button', name='自定义', exact=True).click()
        calendar = export.get_by_role('dialog', name='选择时间范围（北京时间）', exact=True)
        days = calendar.locator('.day')
        first, last = days.nth(4), days.nth(10)
        first_date, last_date = first.get_attribute('aria-label'), last.get_attribute('aria-label')
        first.click()
        last.click()
        calendar.get_by_role('button', name='应用并确定', exact=True).click()
        expect(calendar).to_be_hidden()
        export.get_by_role('switch', name='包含系统消息', exact=True).click()
        export.get_by_role('switch', name='不导出视频', exact=True).click()
        export.get_by_role('textbox', name='关键词过滤', exact=True).fill('合成关键词')
        export.get_by_role('switch', name='使用密码加密压缩包', exact=True).click()
        export.get_by_label('压缩包密码', exact=True).fill('synthetic-password')

        path = export.get_by_role('textbox', name='导出路径', exact=True)
        expect(path).to_have_value('Synthetic exports')
        export.get_by_role('button', name='选择文件夹', exact=True).click()
        start = export.get_by_role('button', name='开始批量导出', exact=True)
        expect(start).to_be_disabled()
        page.wait_for_function("typeof window.__finishOutputPicker==='function'")
        page.evaluate("window.__finishOutputPicker()")
        expect(path).to_have_value('D:/合成归档 #1')
        expect(start).to_be_enabled()
        start.click()
        page.wait_for_function("window.__payloads.at(-1)?.format==='sqlite'")
        payload = page.evaluate('window.__payloads.at(-1)')
        self.assertEqual(set(payload['sessions']), {'friend', 'sample@chatroom'})
        self.assertEqual(payload['timeRange'], 'custom')
        self.assertTrue(payload['start'].startswith(first_date) and payload['end'].startswith(last_date))
        self.assertEqual(payload['query'], '合成关键词')
        self.assertEqual(payload['includeSystemMessages'], False)
        self.assertEqual(payload['skipDownloadResourceTypes'], ['video'])
        self.assertTrue(payload['archiveZip'] and payload['archiveEncrypt'])
        self.assertEqual(payload['archivePassword'], 'synthetic-password')
        self.assertEqual(page.evaluate('window.__wce.state.export_dir'), 'D:/合成归档 #1')
        expect(export).to_be_hidden()
        self.assertEqual(errors, [])

    def test_archive_options_remember_password_presence_and_xlsx_reaches_backend(self):
        page, errors = self.app()
        page.evaluate("window.__wce.chooseItems(['friend'])")
        dialog = page.get_by_role('dialog', name='批量导出聊天记录', exact=True)
        expect(dialog.get_by_role('heading', name='高级选项', exact=True)).to_have_count(0)
        for heading in ('导出路径', '关键词过滤'):
            expect(dialog.get_by_role('heading', name=heading, level=2, exact=True)).to_be_visible()
            expect(dialog.get_by_role('textbox', name=heading, exact=True)).to_be_visible()
        packaging = dialog.get_by_role('region', name='压缩与加密', exact=True)
        zip_switch = packaging.get_by_role('switch', name='导出为 ZIP 压缩包', exact=True)
        encrypt = packaging.get_by_role('switch', name='使用密码加密压缩包', exact=True)
        expect(zip_switch).to_be_visible()
        expect(encrypt).to_be_visible()
        expect(dialog.get_by_text('更多设置', exact=True)).to_have_count(0)
        encrypt.click()
        page.get_by_label('压缩包密码', exact=True).fill('synthetic-password')
        page.keyboard.press('Escape')
        page.get_by_role('dialog', name='批量导出聊天记录', exact=True).wait_for(state='hidden')
        page.wait_for_function('() => window.__prefs.has_password')
        page.evaluate("window.__wce.chooseItems(['friend'])")
        page.wait_for_function('() => document.querySelector("input[type=password]")?.disabled===false')
        self.assertTrue(zip_switch.is_checked())
        self.assertTrue(encrypt.is_checked())
        self.assertEqual(page.get_by_label('压缩包密码', exact=True).input_value(), '')
        self.assertEqual(page.get_by_label('压缩包密码', exact=True).get_attribute('placeholder'), '')
        page.get_by_role('button', name='XLSX', exact=True).click()
        page.get_by_role('button', name='开始批量导出', exact=True).click()
        page.wait_for_function('() => window.__payloads.length===1')
        payload = page.evaluate('window.__payloads[0]')
        self.assertEqual(payload['format'], 'xlsx')
        self.assertEqual((payload['archiveZip'], payload['archiveEncrypt']), (True, True))
        self.assertEqual(errors, [])

    def test_sticker_refresh_keeps_only_chosen_categories(self):
        page, errors = self.app()
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            const response = await invoke(action, payload);
            if (action === 'state') response.result.library.assets_revision = window.__snapshot;
            if (action === 'account_assets') response.result.groups.push({id:'second',name:'专辑',count:1});
            return response;
          };
        }""")
        page.locator('#nav-stickers').click()
        page.locator('.sticker-category-grid button').filter(has_text='合成表情').click()
        page.evaluate("window.__snapshot='updated'")
        page.wait_for_function("()=>window.__wce.state.library.assets_revision==='updated'")
        page.get_by_role('button', name='导出所选分类', exact=True).click()
        page.wait_for_function("()=>window.__assetPayloads.length===1")
        payload = page.evaluate("window.__assetPayloads[0]")
        self.assertEqual((payload['groups'],payload['assetsRevision']),(['second'],'updated'))
        self.assertEqual(errors, [])

    def test_account_more_settings_remember_on_escape_and_export_from_both_pages(self):
        page, errors = self.app()
        for kind, export_label in [('stickers', '导出所选分类'), ('moments', '导出所选朋友圈')]:
            page.evaluate('(tab) => window.__wce.setTab(tab)', kind)
            export = page.get_by_role('button', name=export_label, exact=True)
            export.wait_for()
            option_names = ('尝试下载本机尚未缓存的表情资源',) if kind == 'stickers' else ('导出图片', '导出本地视频')
            for name in option_names:
                option = page.get_by_role('checkbox', name=name, exact=True)
                expect(option).to_be_checked()
                option.press('Space')
                expect(option).not_to_be_checked()
            more = page.get_by_role('button', name='更多设置', exact=True)
            self.assertEqual(page.get_by_role('switch', name='导出为 ZIP 压缩包', exact=True).count(), 0)
            export_box, more_box = export.bounding_box(), more.bounding_box()
            self.assertGreater(more_box['x'], export_box['x'])
            self.assertAlmostEqual(more_box['y'], export_box['y'], delta=2)
            if kind == 'moments':
                for name in option_names:
                    box = page.get_by_role('checkbox', name=name, exact=True).bounding_box()
                    self.assertGreaterEqual(box['x'], more_box['x'] + more_box['width'])
                    self.assertAlmostEqual(box['y'] + box['height']/2, more_box['y'] + more_box['height']/2, delta=2)
            more.click()
            dialog = page.get_by_role('dialog', name='更多设置', exact=True)
            encrypt = dialog.get_by_role('switch', name='使用密码加密压缩包', exact=True)
            if kind == 'stickers':
                encrypt.click()
                dialog.get_by_label('压缩包密码', exact=True).fill('synthetic-assets-password')
                page.keyboard.press('Escape')
                page.wait_for_function('() => window.__prefs.has_password')
            else:
                self.assertTrue(encrypt.is_checked())
                self.assertTrue(dialog.get_by_role('switch', name='导出为 ZIP 压缩包', exact=True).is_checked())
                self.assertEqual(dialog.get_by_label('压缩包密码', exact=True).input_value(), '')
                dialog.get_by_role('button', name='完成', exact=True).click()
            dialog.wait_for(state='hidden')
            export.click()
            page.wait_for_function('(kind) => window.__assetPayloads.some(payload => payload.kind===kind)', arg=kind)
            payload = page.evaluate('window.__assetPayloads.at(-1)')
            self.assertEqual((payload['archiveZip'], payload['archiveEncrypt']), (True, True))
            for key in (('download',) if kind == 'stickers' else ('includeImages', 'includeVideos')):
                self.assertIs(payload[key], False)
        self.assertEqual(errors, [])

    def test_moments_account_placeholder_and_dismissed_timeline_help(self):
        page, errors = self.app()
        page.locator('#nav-moments').click()
        page.get_by_role('button', name='指定账号', exact=True).click()
        author = page.get_by_label('选择或填写微信账号', exact=True)
        help_text = '列表包含本机朋友圈缓存中出现的账号，重名时请选择具体 UID'
        expect(author).to_have_attribute('placeholder', f'UID、微信号或可唯一匹配的昵称（{help_text}）')
        expect(author).to_have_accessible_description(help_text)

        timeline = page.get_by_role('button', name='公共朋友圈', exact=True)
        timeline.click()
        hint = page.get_by_text('导出当前账号平时可读取', exact=False)
        close = page.get_by_role('button', name='不再显示公共朋友圈说明', exact=True)
        expect(hint).to_be_visible()
        close.click()
        expect(hint).to_have_count(0)
        page.locator('#nav-overview').click()
        page.locator('#nav-moments').click()
        timeline.click()
        expect(close).to_have_count(0)
        page.reload()
        page.locator('#nav-moments').click()
        timeline.click()
        expect(hint).to_have_count(0)
        expect(close).to_have_count(0)
        self.assertEqual(errors, [])

    def test_dismissing_favorites_help_is_remembered_separately(self):
        page, errors = self.app()
        page.get_by_role('button', name='收藏', exact=True).click()
        close = page.get_by_role('button', name='不再显示收藏说明', exact=True)
        hint = page.get_by_text('在电脑微信打开需要的收藏，再回到这里刷新。', exact=True)
        expect(hint).to_be_visible()
        close.click()
        expect(hint).to_have_count(0)
        page.locator('#nav-moments').click()
        page.get_by_role('button', name='公共朋友圈', exact=True).click()
        expect(page.get_by_role('button', name='不再显示公共朋友圈说明', exact=True)).to_be_visible()

        page.reload()
        page.locator('#nav-favorites').click()
        expect(page.get_by_role('button', name='导出所选收藏', exact=True)).to_be_visible()
        expect(hint).to_have_count(0)
        expect(close).to_have_count(0)
        self.assertEqual(errors, [])

    def test_marked_explanatory_copy_is_removed(self):
        page, errors = self.app()
        page.evaluate("window.__wce.setTab('settings')")
        for text in ('已完成的导出保留在各自的任务文件夹中。', '当前缓存位置', '迁移会复制并校验缓存。',
                     '选择你喜欢的主题色', '颜色和浅色 / 深色模式会自动记住', '回顾连接微信、浏览与导出的基本步骤。'):
            self.assertEqual(page.get_by_text(text, exact=False).count(), 0)
        page.evaluate("window.__wce.setTab('about')")
        self.assertEqual(page.get_by_text('原作者与来源详见随附的', exact=False).count(), 0)
        page.evaluate("window.__wce.setTab('moments')")
        self.assertEqual(page.get_by_text('按账号范围和日期整理朋友圈', exact=False).count(), 0)
        page.evaluate("window.__wce.chooseItems(['friend'])")
        self.assertEqual(page.get_by_text('以上设置同样作用于引用回复与合并转发中的资源', exact=False).count(), 0)
        self.assertEqual(page.get_by_text('按上方设置保存可用资源', exact=False).count(), 0)
        self.assertEqual(errors, [])

    def test_notice_width_matches_update_and_connection_hint_is_centered(self):
        page, errors = self.app()
        page.get_by_role('button', name='公告', exact=True).click()
        notice = page.get_by_role('dialog', name='Moect 公告', exact=True)
        notice.wait_for()
        page.wait_for_function('() => document.querySelector(".notice-dialog").getBoundingClientRect().width>=629.9')
        notice_width = notice.bounding_box()['width']
        self.assertAlmostEqual(notice_width, 630, delta=1)
        notice.get_by_role('button', name='关闭', exact=True).click()
        notice.wait_for(state='hidden')
        page.get_by_role('button', name='检查更新', exact=True).click()
        update = page.get_by_role('dialog', name='软件更新', exact=True)
        update.wait_for()
        page.wait_for_function('() => document.querySelector(".update-dialog").getBoundingClientRect().width>=629.9')
        self.assertAlmostEqual(update.bounding_box()['width'], notice_width, delta=1)
        update.get_by_role('button', name='关闭', exact=True).click()
        update.wait_for(state='hidden')
        page.get_by_role('button', name='连接微信', exact=True).click()
        connect = page.get_by_role('dialog', name='连接微信', exact=True)
        hint = connect.get_by_text('请先打开电脑微信并登录', exact=True)
        hint.wait_for()
        expect(connect.get_by_text('请先打开并登录电脑微信', exact=True)).to_have_count(0)
        hint_box = hint.bounding_box()
        button_box = connect.get_by_role('button', name='重新检测', exact=True).bounding_box()
        self.assertAlmostEqual(hint_box['y']+hint_box['height']/2, button_box['y']+button_box['height']/2, delta=1)
        self.assertEqual(errors, [])

    def test_update_download_progress_stays_above_scrollable_release_notes(self):
        page, errors = self.app(viewport={'width': 1050, 'height': 560})
        page.evaluate("""() => {
          const api = window.pywebview.api;
          const invoke = api.invoke;
          const status = {
            configured: true, has_update: true, latest_version: '1.4.0',
            release: {notes: '合成更新内容。\\n\\n'.repeat(40)}, download: {status: 'idle'},
          };
          api.invoke = async (action, payload) => {
            if (action === 'update_download')
              status.download = {status: 'downloading', progress: 37, received: 37*1024**2, total: 100*1024**2};
            if (action === 'online_status' || action === 'update_download') return {result: structuredClone(status)};
            return invoke(action, payload);
          };
        }""")
        page.locator('.online-update-shortcut').click()
        dialog = page.get_by_role('dialog', name='软件更新')
        dialog.get_by_role('button', name='检查更新', exact=True).click()
        download = dialog.get_by_role('button', name='下载更新', exact=True)
        expect(download).to_be_enabled()
        download.click()
        progress = dialog.get_by_role('progressbar', name='更新下载进度')
        expect(progress).to_be_in_viewport()
        expect(progress).to_have_attribute('aria-valuenow', '37')
        version = dialog.locator('.online-version-copy').first.bounding_box()
        notes = dialog.locator('.online-release-notes')
        bar_y = progress.bounding_box()['y']
        self.assertGreater(bar_y, version['y'] + version['height'])
        self.assertLess(bar_y, notes.bounding_box()['y'])
        self.assertGreater(notes.evaluate('node => {node.scrollTop = node.scrollHeight; return node.scrollTop}'), 0)
        self.assertAlmostEqual(progress.bounding_box()['y'], bar_y, delta=1)
        self.assertEqual(errors, [])

    def test_centered_dialog_animates_background_and_content_together(self):
        page, errors = self.app(viewport={'width': 1061, 'height': 719}, device_scale_factor=1.5)
        page.emulate_media(reduced_motion='no-preference')
        trigger = page.locator('.sidebar-actions').get_by_role('button', name='检查更新', exact=True)
        result = trigger.evaluate("""async button => {
          const frame = () => new Promise(requestAnimationFrame);
          button.click();
          await frame();
          await frame();
          const dialog = document.querySelector('.update-dialog[data-state="open"]');
          const overlay = document.querySelector('.moect-centered-overlay[data-state="open"]');
          const surface = dialog.querySelector('.moect-dialog-surface');
          const header = dialog.querySelector('.online-dialog-header');
          const title = header.querySelector('h2');
          const track = (element, property) => element.getAnimations().find(a => a.transitionProperty === property);
          const transitions = () => [track(dialog, 'scale'), track(dialog, 'clip-path'),
            track(surface, 'scale'), track(surface, 'opacity'), track(header, 'opacity'), track(overlay, 'opacity')];
          const start = transitions();
          const sample = (tracks, time) => {
            for (const animation of tracks) {
              animation.pause();
              animation.currentTime = time;
            }
            const {x, y} = title.getBoundingClientRect();
            const plate = surface.getBoundingClientRect(), panel = dialog.getBoundingClientRect();
            return {
              position: [x, y],
              scale: parseFloat(getComputedStyle(dialog).scale),
              surface: plate.width / panel.width,
              center: [plate.x + plate.width/2, plate.y + plate.height/2],
              clipped: !dialog.contains(document.elementFromPoint(panel.x+30, panel.y+30)),
              glass: Number(getComputedStyle(surface).opacity),
              text: Number(getComputedStyle(header).opacity),
              shade: Number(getComputedStyle(overlay).opacity),
              blur: getComputedStyle(overlay).backdropFilter,
              layoutWidth: surface.offsetWidth
            };
          };
          const seed = sample(start, 0), expanding = sample(start, 100), early = sample(start, 145);
          const rebound = sample(start, 220), settling = sample(start, 390);
          for (const animation of start) animation.finish();
          await frame();
          const {x, y} = title.getBoundingClientRect();
          const background = getComputedStyle(overlay).backgroundColor;
          dialog.querySelector('button[aria-label="关闭"]').click();
          await frame();
          await frame();
          const end = transitions();
          return {seed, expanding, early, rebound, background, settling, settledPosition: [x, y],
            closing: sample(end, 95), retreat: sample(end, 155)};
        }""")
        self.assertEqual(result['background'], 'rgba(0, 0, 0, 0)')
        self.assertAlmostEqual(result['seed']['glass'], .78, delta=.01)
        self.assertTrue(result['expanding']['clipped'])
        self.assertGreater(result['expanding']['text'], 0)
        self.assertFalse(result['settling']['clipped'])
        for step in ('seed', 'expanding', 'early', 'rebound', 'closing', 'retreat'):
            for a,b in zip(result[step]['center'], result['settling']['center']):
                self.assertAlmostEqual(a, b, delta=.1)
        early = result['early']
        self.assertTrue(0.91 < early['scale'] < 1)
        self.assertTrue(early['surface'] < 1 and 0.3 < early['text'] < 0.85)
        self.assertGreater(result['rebound']['scale'], 1)
        self.assertTrue(1.02 < result['rebound']['surface'] < 1.04)
        self.assertEqual(result['retreat']['text'], 0)
        self.assertTrue(0 < result['retreat']['glass'] < result['closing']['glass'])
        self.assertTrue(0 < result['retreat']['surface'] < result['closing']['surface'] < 1)
        self.assertEqual(result['settling']['scale'], 1)
        self.assertEqual(result['settling']['position'], result['settledPosition'])
        for step in (early, result['closing']):
            self.assertTrue(0 < step['shade'] < 1)
            self.assertEqual(step['blur'], 'blur(8px)')
            self.assertEqual(step['layoutWidth'], result['settling']['layoutWidth'])
        self.assertEqual(errors, [])

    def test_centered_dialog_escape_reverses_from_partial_size(self):
        page, errors = self.app()
        page.emulate_media(reduced_motion='no-preference')
        page.evaluate("document.documentElement.classList.add('dark')")
        trigger = page.locator('.sidebar-actions').get_by_role('button', name='检查更新', exact=True)
        state, partial, start, closing = trigger.evaluate("""async button => {
          const frame = () => new Promise(requestAnimationFrame);
          button.click();
          await frame();
          await frame();
          const dialog = document.querySelector('.update-dialog[data-state="open"]');
          const glass = dialog.querySelector('.moect-dialog-surface');
          const widthAt = time => {
            for (const animation of dialog.getAnimations({subtree:true})) {
              if (!animation.transitionProperty) continue;
              animation.pause();
              animation.currentTime = time;
            }
            const {width} = glass.getBoundingClientRect();
            return width / dialog.offsetWidth;
          };
          const partial = widthAt(110);
          document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true}));
          await frame();
          return [dialog.dataset.state, partial, widthAt(0), widthAt(120)];
        }""")
        self.assertEqual(state, 'closed')
        self.assertTrue(0 < closing < partial < .9)
        self.assertAlmostEqual(partial, start, delta=.002)
        expect(page.locator('.moect-centered-overlay')).to_have_count(0)
        expect(page.locator('.update-dialog')).to_have_count(0)
        expect(page.locator('#root')).to_have_css('filter', 'none')
        trigger.click()
        expect(page.get_by_role('dialog', name='软件更新')).to_be_visible()
        self.assertEqual(errors, [])

    def test_connection_dialog_scrolls_accounts_and_keeps_actions_visible(self):
        page, errors = self.app(viewport={'width':1062,'height':680})
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async (action,payload)=>{
            if(action==='detect')return {result:{running:true,accounts:Array.from({length:32},(_,i)=>({
              id:'account-'+i,name:'Account '+i,wxid:'synthetic-'+i,
            }))}};
            if(action==='connect'){window.__connectedAccount=payload.accountId;return {result:{job:'synthetic-connect'}};}
            return invoke(action,payload);
          };
        }''')
        page.get_by_role('button',name='连接微信',exact=True).click()
        dialog=page.get_by_role('dialog',name='连接微信',exact=True)
        expect(dialog.get_by_role('radio')).to_have_count(32)
        expect(dialog.get_by_role('heading',name='连接微信',exact=True)).to_be_in_viewport(ratio=1)
        connect=dialog.get_by_role('button',name='连接并整理',exact=True)
        for button in ('手动选择数据目录','重新检测','连接并整理'):
            expect(dialog.get_by_role('button',name=button,exact=True)).to_be_in_viewport(ratio=1)
        accounts=dialog.get_by_role('group',name='微信账号')
        self.assertTrue(accounts.evaluate('el => el.scrollHeight > el.clientHeight'))
        before=connect.bounding_box()
        accounts.hover()
        page.mouse.wheel(0,3000)
        last=accounts.get_by_role('radio',name=re.compile(r'微信 synthetic-31$'))
        expect(last).to_be_in_viewport(ratio=1)
        last.click()
        last.press('ArrowUp')
        expect(accounts.get_by_role('radio',name=re.compile(r'微信 synthetic-30$'))).to_be_checked()
        self.assertAlmostEqual(connect.bounding_box()['y'],before['y'],delta=1)
        connect.click()
        self.assertEqual(page.evaluate('window.__connectedAccount'),'account-30')
        self.assertEqual(errors,[])

    def test_local_media_preview_and_storage_and_diagnostic_entries_are_operable(self):
        page, errors = self.app()
        page.evaluate("window.__wce.showPreview('friend')")
        preview = page.get_by_role('dialog', name='普通好友', exact=True)
        thumbnail = preview.get_by_role('button', name='放大图片', exact=True)
        thumbnail.click()
        image_window = page.get_by_role('dialog', name='图片预览', exact=True)
        expect(image_window.get_by_alt_text('放大预览', exact=True)).to_be_visible()
        expect(image_window).to_have_attribute('data-dialog-trigger-shape', '')
        expect(image_window.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
        image_overlay = page.locator('.moect-centered-overlay[data-state=open]:not(.moect-page-blur)')
        expect(image_overlay).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
        expect(image_overlay).to_have_css('backdrop-filter', 'blur(8px)')
        expect(page.locator('.moect-page-blur[data-state=open]')).to_have_count(1)
        page.keyboard.press('Escape')
        expect(image_window).to_be_hidden()
        expect(preview).to_be_visible()
        expect(thumbnail).to_be_focused()
        thumbnail.click()
        expect(image_window).to_be_visible()
        image_overlay.click(position={'x': 32, 'y': 300})
        expect(image_window).to_be_hidden()
        expect(preview).to_be_visible()
        thumbnail.click()
        image_window.get_by_role('button', name='关闭', exact=True).click()
        expect(image_window).to_be_hidden()
        expect(preview).to_be_visible()
        page.keyboard.press('Escape')
        expect(preview).to_be_hidden()
        page.evaluate("window.__wce.setTab('settings')")
        page.get_by_role('button', name='清理过期快照与缓存', exact=True).click()
        page.get_by_role('button', name='开始清理', exact=True).click()
        page.get_by_role('button', name='导出诊断信息', exact=True).click()
        page.wait_for_function('() => window.__calls.includes("storage_cleanup") && window.__calls.includes("choose_diagnostics")')
        self.assertEqual(errors, [])

    def select_preview_range(self, preview):
        preview.get_by_role('button', name='选择时间范围', exact=True).click()
        calendar = preview.get_by_role('dialog', name='选择时间范围（北京时间）', exact=True)
        days = calendar.locator('.day')
        first, last = days.nth(4), days.nth(10)
        start, end = first.get_attribute('aria-label'), last.get_attribute('aria-label')
        first.click()
        last.click()
        calendar.get_by_role('button', name='应用并确定', exact=True).click()
        expect(calendar).to_be_hidden()
        return f'{start}T00:00', f'{end}T23:59'

    def clear_preview_range(self, preview):
        picker = preview.locator('moect-date-range')
        picker.locator('button.trigger').click()
        calendar = picker.get_by_role('dialog', name='选择时间范围（北京时间）', exact=True)
        calendar.get_by_role('button', name='清除', exact=True).click()
        expect(picker.get_by_role('button', name='选择时间范围', exact=True)).to_be_visible()

    def test_preview_retries_the_same_page_and_clears_applied_filters(self):
        page, errors = self.app()
        page.evaluate("""() => {
          const invoke=window.pywebview.api.invoke;
          window.__previewRequests=[];
          let failNextPage=true;
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action!=='qce_preview')return invoke(action,payload);
            window.__previewRequests.push(payload);
            if(payload.page===2 && failNextPage){
              failNextPage=false;
              return {error:'合成分页故障'};
            }
            const {result}=await invoke(action,payload);
            result.totalPages=2;
            result.hasNext=payload.page<2;
            Object.assign(result.messages[0],{
              msgTime:1e30,isSystem:true,elements:[{textElement:{content:'合成预览页 '+payload.page}}]
            });
            return {result};
          };
          window.__wce.showPreview('friend');
        }""")
        page.get_by_text('合成预览页 1', exact=True).wait_for()
        page.get_by_role('button', name='下一页', exact=True).click()
        page.get_by_text('合成分页故障', exact=True).wait_for()
        page.get_by_role('button', name='重试', exact=True).click()
        page.get_by_text('合成预览页 2', exact=True).wait_for()
        self.assertEqual(page.evaluate('window.__previewRequests.at(-1).page'), 2)

        preview = page.get_by_role('dialog', name='普通好友', exact=True)
        start, end = self.select_preview_range(preview)
        page.wait_for_function("""([start, end]) => {
          const filter = window.__previewRequests.at(-1).filter;
          return filter.startTime === Date.parse(start + ':00+08:00')
            && filter.endTime === Date.parse(end + ':59.999+08:00');
        }""", arg=[start, end])
        self.clear_preview_range(preview)
        page.wait_for_function('() => !window.__previewRequests.at(-1).filter.startTime')

        search = page.get_by_placeholder('搜索消息内容...')
        search.fill('关键词')
        page.get_by_role('button', name='搜索', exact=True).click()
        page.wait_for_function("window.__previewRequests.at(-1).filter.query === '关键词'")
        search.fill('')
        page.get_by_role('button', name='清除搜索', exact=True).click()
        page.wait_for_function("window.__previewRequests.at(-1).filter.query === ''")
        self.assertEqual(errors, [])

    def test_export_from_preview_keeps_the_selected_date_range(self):
        page, errors = self.app()
        page.emulate_media(reduced_motion='no-preference')
        page.evaluate("window.__wce.showPreview('friend')")
        preview = page.get_by_role('dialog', name='普通好友', exact=True)
        start, end = self.select_preview_range(preview)
        preview.get_by_role('button', name='导出', exact=True).click()
        export = page.get_by_role('dialog', name='批量导出聊天记录', exact=True)
        expect(export.get_by_text(f'{start.replace("T", " ")} 至 {end.replace("T", " ")}', exact=True)).to_be_visible()
        expect(export).to_have_attribute('data-dialog-trigger-shape', '')
        expect(export.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            if (action === 'archive_preferences' && payload.zip === true) {
              await new Promise(resolve => { window.__finishPreferenceWrite = resolve; });
            }
            return invoke(action, payload);
          };
        }""")
        export.get_by_role('switch', name='导出为 ZIP 压缩包', exact=True).click()
        page.wait_for_function("typeof window.__finishPreferenceWrite === 'function'")
        export.get_by_role('button', name='开始批量导出', exact=True).click()
        expect(export.get_by_role('button', name='正在创建任务…', exact=True)).to_be_disabled()
        self.assertEqual(page.evaluate('window.__payloads.length'), 0)
        page.evaluate('window.__finishPreferenceWrite()')
        page.wait_for_function('window.__payloads.length===1')
        payload = page.evaluate('window.__payloads[0]')
        self.assertEqual((payload['timeRange'],payload['start'],payload['end']), ('custom',start,end))
        self.assertTrue(payload['archiveZip'])
        self.assertEqual(errors, [])

    def test_session_workspaces_use_shared_dialog_exit_and_window_controls(self):
        page, errors = self.app()
        page.emulate_media(reduced_motion='no-preference')
        page.locator('#nav-sessions').click()
        row = page.get_by_role('button', name='预览会话 普通好友', exact=True)
        page.evaluate("""() => {
          window.__sessionDialogExits = [];
          document.addEventListener('animationstart', event => {
            if (event.animationName === 'moect-dialog-dismiss' && event.target.getAttribute('role') === 'dialog') {
              window.__sessionDialogExits.push(event.target.getAttribute('aria-labelledby'));
            }
          });
        }""")
        for opener, name in ((row, '普通好友'), (row.get_by_role('button', name='导出', exact=True), '批量导出聊天记录')):
            with self.subTest(name=name):
                opener.click()
                dialog = page.get_by_role('dialog', name=name, exact=True)
                expect(dialog).to_have_attribute('data-dialog-trigger-shape', '')
                expect(dialog.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
                titlebar = dialog.locator('.moect-workspace-titlebar')
                alpha = titlebar.evaluate("""bar => {
                  const canvas = document.createElement('canvas');
                  const ctx = canvas.getContext('2d');
                  ctx.fillStyle = getComputedStyle(bar).backgroundColor;
                  ctx.fillRect(0, 0, 1, 1);
                  return ctx.getImageData(0, 0, 1, 1).data[3];
                }""")
                self.assertTrue(0 < alpha < 255)
                dialog.get_by_role('button', name='最小化', exact=True).click()
                page.wait_for_function('() => window.__calls.includes("window_minimize")')
                dialog_id = dialog.get_attribute('aria-labelledby')
                page.mouse.click(9, 350)
                page.wait_for_function('id => window.__sessionDialogExits.includes(id)', arg=dialog_id)
                expect(dialog).to_be_hidden()
        self.assertEqual(errors, [])

    def test_session_workspaces_align_content_and_keep_toasts_above_glass(self):
        page, errors = self.app(viewport={'width': 1320, 'height': 800})
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) =>
            ['reconnect', 'export'].includes(action)
              ? {error: '合成操作失败'}
              : invoke(action, payload);
        }""")
        page.evaluate("window.__wce.showPreview('friend')")
        preview = page.get_by_role('dialog', name='普通好友', exact=True)
        expect(preview.get_by_alt_text('微信图片', exact=True)).to_be_visible()
        frame = preview.bounding_box()
        self.assertAlmostEqual(frame['x'], 16, delta=1)
        self.assertAlmostEqual(frame['width'], 1288, delta=1)
        self.assertAlmostEqual(frame['x'] + frame['width'] / 2, 660, delta=1)
        bar = preview.locator('.moect-workspace-titlebar').bounding_box()
        self.assertAlmostEqual(bar['x'], 0, delta=1)
        self.assertAlmostEqual(bar['width'], 1320, delta=1)
        avatar = preview.locator('.flex.gap-3.rounded-xl > div').first
        picker = preview.get_by_role('button', name='选择时间范围', exact=True)
        self.assertAlmostEqual(avatar.bounding_box()['x'], picker.bounding_box()['x'], delta=1)

        for dialog, action in ((preview, '刷新'), (None, '开始批量导出')):
            if dialog is None:
                preview.get_by_role('button', name='导出', exact=True).click()
                dialog = page.get_by_role('dialog', name='批量导出聊天记录', exact=True)
                options = dialog.get_by_role('heading', name='导出格式', exact=True)
                inset = options.evaluate("""heading => {
                  const scroll = heading.closest('.overflow-y-auto');
                  const edge = scroll.getBoundingClientRect();
                  const frame = scroll.closest('[role=dialog]').getBoundingClientRect();
                  return [edge.top - frame.top, frame.right - edge.right, scroll.scrollHeight - scroll.clientHeight];
                }""")
                self.assertGreaterEqual(min(inset[:2]), 7)
                self.assertGreater(inset[2], 0)
                page.set_viewport_size({'width': 1062, 'height': 680})
                formats = dialog.get_by_role('group', name='导出格式', exact=True)
                expect(formats.get_by_role('button')).to_have_text(['HTML', 'JSON', 'TXT', 'CSV', 'JSONL', 'MD', 'XLSX', 'SQLite'])
                self.assertTrue(formats.evaluate("""group => {
                  const tops = [...group.querySelectorAll('button')].map(button => button.offsetTop);
                  return tops.every(top => top === tops[0]) && group.scrollWidth === group.clientWidth;
                }"""))
            dialog.get_by_role('button', name=action, exact=True).click()
            toast = page.locator('[data-qce-toaster] .toast-glass').filter(has_text='合成操作失败')
            expect(toast).to_be_visible()
            expect(toast).to_have_count(1)
            dismiss = toast.get_by_role('button', name='关闭提示', exact=True)
            dismiss.hover()
            dismiss.click()
            expect(toast).to_be_hidden()
            expect(dialog).to_be_visible()
        self.assertEqual(errors, [])

    def test_cache_migration_displays_the_worker_result_in_settings(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          let picked=false;
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action==='choose_cache'){
              picked=true;
              return {result:{job:'synthetic-migration'}};
            }
            const response=await invoke(action,payload);
            if(action==='state'&&picked){
              response.result.tasks=[{id:'synthetic-migration',kind:'storage_migrate',status:'failed',
                detail:'所选文件夹位于当前缓存目录内，请选择上一级或其他位置。'}];
            }
            return response;
          };
        }''')
        page.evaluate("window.__wce.setTab('settings')")
        page.get_by_role('button',name='更改缓存位置',exact=True).click()
        page.get_by_role('status').get_by_text('所选文件夹位于当前缓存目录内',exact=False).wait_for()
        self.assertEqual(errors, [])

    def test_batch_task_expands_and_refreshes_conversation_progress(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.__scanned=250;
          window.__progressOffsets=[];
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action==='task_session_progress'){
              window.__progressOffsets.push(payload.offset);
              const rows=payload.offset?[{name:'第二页会话',status:'queued',scanned:0,count:0,total:null}]:
                [{name:'测试群',status:'running',scanned:window.__scanned,count:2,total:1000}];
              return {result:{rows,total:41,limit:40}};
            }
            const response=await invoke(action,payload);
            if(action==='state'){
              response.result.tasks=[{id:'synthetic-batch',kind:'export',category:'sessions',format:'html',
                title:'批量导出 · 41 个会话',status:'running',progress:25,count:2,session_total:41,
                has_session_progress:true,created_at:'2026-11-20 00:00'}];
            }
            return response;
          };
        }''')
        page.evaluate("window.__wce.setTab('tasks')")
        toggle=page.get_by_role('button',name='批量导出 · 41 个会话',exact=True)
        toggle.wait_for()
        self.assertEqual(page.evaluate('window.__progressOffsets'), [])
        toggle.click()
        progress=page.get_by_role('progressbar',name='测试群的导出进度')
        progress.wait_for()
        self.assertEqual(progress.get_attribute('aria-valuenow'), '25')
        page.evaluate('window.__scanned=500')
        page.wait_for_selector('[aria-label="测试群的导出进度"][aria-valuenow="50"]')
        page.get_by_role('button',name='下一页',exact=True).click()
        page.get_by_text('第二页会话',exact=True).wait_for()
        self.assertIn(40, page.evaluate('window.__progressOffsets'))
        toggle.press('Enter')
        self.assertFalse(page.get_by_role('list',name='各会话导出进度').is_visible())
        self.assertEqual(errors,[])

    def test_manual_media_retry_requests_key_recovery_and_displays_the_image(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.__mediaPayloads=[];
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action==='preview_media'){
              window.__mediaPayloads.push(payload);
              return {result:payload.retry ? {kind:'image',url:window.__image} : {notice:'合成图片等待解密'}};
            }
            return invoke(action,payload);
          };
        }''')
        page.evaluate("window.__wce.showPreview('friend')")
        page.get_by_text('合成图片等待解密', exact=True).wait_for()
        self.assertEqual(page.evaluate('window.__mediaPayloads.map(row=>row.retry)'), [False])
        page.get_by_role('button', name='重试读取', exact=True).click()
        image = page.get_by_alt_text('微信图片', exact=True)
        image.wait_for()
        self.assertTrue(image.evaluate('(img) => img.complete && img.naturalWidth > 0'))
        self.assertEqual(page.evaluate('window.__mediaPayloads.map(row=>row.retry)'), [False, True])
        self.assertEqual(page.get_by_role('button', name='重试读取', exact=True).count(), 0)
        self.assertEqual(errors, [])

    def test_fast_resource_tasks_notify_once_with_the_correct_category(self):
        old = dict(id='old',kind='refresh_assets',title='上次刷新',status='completed')
        page, errors = self.app(tasks=[old])
        cards = page.locator('[data-qce-toaster] .toast-glass')
        for name, status, text in [('favorites','completed','收藏快照已更新'),
                                   ('stickers','completed','所选表情资源已处理'),
                                   ('other','failed','刷新测试失败')]:
            page.evaluate("""task => window.__fixtureTasks.unshift(task)""",
                          dict(id=name,kind='refresh_assets',category=name,title='刷新',status=status,detail=text))
            expect(cards.filter(has_text=text)).to_have_count(1)
        expect(cards.filter(has_text='表情包和朋友圈快照已更新')).to_have_count(0)
        self.assertEqual(errors, [])

    def test_image_recovery_action_refreshes_preview_without_another_process_scan(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.__recovered=false;window.__recoveryTasks=[];window.__mediaRetries=[];
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action==='recover_images'){
              window.__calls.push(action);
              window.__recoveryTasks=[{id:'recovery',kind:'recover_images',title:'恢复图片读取',status:'running',progress:20}];
              return {result:{job:'recovery'}};
            }
            if(action==='preview_media'){
              window.__mediaRetries.push(payload.retry);
              return {result:window.__recovered?{kind:'image',url:window.__image}:{notice:'合成图片等待恢复'}};
            }
            const response=await invoke(action,payload);
            if(action==='state'){
              response.result.tasks=structuredClone(window.__recoveryTasks);
              response.result.library.data_revision=window.__recovered?'recovered':'original';
            }
            return response;
          };
        }''')
        page.evaluate("window.__wce.setTab('sessions')")
        page.get_by_role('button', name='恢复图片读取', exact=True).click()
        self.assertNotIn('recover_images',page.evaluate('window.__calls'))
        page.get_by_role('button',name='开始恢复',exact=True).click()
        page.evaluate("window.__wce.showPreview('friend')")
        page.get_by_text('合成图片等待恢复', exact=True).wait_for()
        page.wait_for_function('() => window.__wce.state.tasks.some(task=>task.kind==="recover_images")')
        page.evaluate("window.__recovered=true;window.__recoveryTasks[0].status='completed'")
        page.get_by_alt_text('微信图片', exact=True).wait_for()
        self.assertTrue(all(value is False for value in page.evaluate('window.__mediaRetries')))
        self.assertEqual(page.evaluate('window.__calls.filter(action=>action==="recover_images").length'), 1)
        self.assertEqual(errors, [])

    def test_preview_renders_all_preset_faces_in_text_quotes_and_forward_records(self):
        page, errors = self.app()
        external = []
        page.on('request', lambda request: external.append(request.url)
                if request.url.startswith(('http:', 'https:')) and not request.url.startswith('http://127.0.0.1:') else None)
        tokens = ''.join('[' + name + ']' for name in PANEL_ORDER)
        text = tokens + '\n连续[抠鼻][抠鼻] 普通[未定义] https://example.com/[捂脸] 😂 <img src=x onerror=alert(1)>'
        page.evaluate('''text => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='qce_preview'){
              const template=response.result.messages[0];
              response.result.messages=[
                {...template,msgId:'faces',richContent:{reply:{sender:'引用者',text:'[捂脸]'}},elements:[{textElement:{content:text}}]},
                {...template,msgId:'forward',richContent:{forward:{title:'合成转发表情',total:1,messages:[{sender:'转发者',text:'[抠鼻][捂脸]'}]}},elements:[]}
              ];
              response.result.totalCount=2;
            }
            return response;
          };
        }''', text)
        page.evaluate("window.__wce.showPreview('friend')")
        page.wait_for_function('() => document.querySelectorAll("img.moect-inline-face").length===112')
        page.wait_for_function('() => Array.from(document.querySelectorAll("img.moect-inline-face")).every(image=>image.complete&&image.naturalWidth>0)')
        self.assertTrue(set('[' + name + ']' for name in PANEL_ORDER).issubset(
            set(page.locator('img.moect-inline-face').evaluate_all('(images)=>images.map(image=>image.alt)'))))
        self.assertEqual(page.get_by_role('link', name='https://example.com/[捂脸]', exact=True).count(), 1)
        self.assertIn('普通[未定义]', page.locator('body').inner_text())
        self.assertIn('<img src=x onerror=alert(1)>', page.locator('body').inner_text())
        before = page.url
        page.get_by_alt_text('[抠鼻]', exact=True).first.click()
        self.assertEqual(page.url, before)
        page.locator('summary').filter(has_text='合成转发表情').click()
        page.wait_for_function('() => document.querySelectorAll("img.moect-inline-face").length===114')
        page.get_by_alt_text('[囧]', exact=True).dispatch_event('error')
        page.get_by_alt_text('[囧]', exact=True).wait_for(state='detached')
        self.assertIn('[囧]', page.locator('body').inner_text())
        self.assertEqual(external, [])
        self.assertEqual(errors, [])

    def test_offline_builtin_faces_preserve_search_quotes_forward_pages_and_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = Archive(fixture(root/'db', count=3))
            try:
                messages = list(archive.messages(SESSION))
                messages[0]['text'] = '[抠鼻][抠鼻][捂脸]普通[未定义] https://example.com/[捂脸]'
                messages[1].update(text='回复[囧]', quote={'text':'[捂脸]','kind':'text','sender':'引用者'})
                child = dict(messages[0], text='[庆祝][捂脸]', server_id='900')
                messages[2]['forward'] = {'title':'合成转发表情','messages':[child],'total':1}
                output = root/'output';output.mkdir()
                with patch.object(archive, 'messages', return_value=iter(messages)), patch.object(ResourceStore, 'enrich', side_effect=lambda row: row):
                    result = export_session(archive, archive.sessions()[0], {'format':'html','includeAvatars':False}, output, ASSETS, lambda _:None, lambda:None)
                context = self.browser.new_context()
                try:
                    page = context.new_page();errors=[];external=[]
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('request', lambda request: external.append(request.url) if request.url.startswith(('http:', 'https:')) else None)
                    page.goto(Path(result['path']).as_uri())
                    page.wait_for_function('() => !reading && total===3')
                    self.assertEqual(page.locator('img.moect-inline-face').count(), 7)
                    page.wait_for_function('() => Array.from(document.querySelectorAll("img.moect-inline-face")).every(image=>image.complete&&image.naturalWidth>0)')
                    page.get_by_alt_text('[抠鼻]', exact=True).first.click()
                    self.assertFalse(page.get_by_role('dialog', name='图片预览', exact=True).is_visible())
                    page.locator('#search').fill('[抠鼻]')
                    page.get_by_role('button', name='筛选', exact=True).click()
                    page.wait_for_function('() => !reading && total===1')
                    self.assertEqual(page.locator('img.moect-inline-face').count(), 3)
                    page.get_by_role('button', name='显示全部', exact=True).click()
                    page.wait_for_function('() => !reading && total===3')
                    href = page.locator('.forward-card').get_attribute('href')
                    forwarded = context.new_page()
                    forwarded.goto((Path(result['path']).parent/href).as_uri())
                    forwarded.wait_for_function('() => !reading && total===1')
                    self.assertEqual(forwarded.locator('img.moect-inline-face').count(), 2)
                    forwarded.wait_for_function('() => Array.from(document.querySelectorAll("img.moect-inline-face")).every(image=>image.complete&&image.naturalWidth>0)')
                    page.get_by_alt_text('[囧]', exact=True).dispatch_event('error')
                    page.get_by_alt_text('[囧]', exact=True).wait_for(state='detached')
                    self.assertIn('[囧]', page.locator('#messages').inner_text())
                    self.assertEqual(external, [])
                    self.assertEqual(errors, [])
                finally:
                    context.close()
            finally:
                archive.close()

    def test_moments_photos_open_in_the_shared_glass_preview(self):
        page, errors = self.app()
        def data_image(size):
            picture = io.BytesIO()
            Image.new('RGB', size, (70, 42, 120)).save(picture, format='PNG')
            return 'data:image/png;base64,' + base64.b64encode(picture.getvalue()).decode()
        thumbnail, full = data_image((64, 32)), data_image((960, 480))
        page.evaluate("""([thumbnail, full]) => {
          const invoke = window.pywebview.api.invoke;
          window.__momentImageRequests = [];
          window.pywebview.api.invoke = async (action, payload) => {
            if (action === 'preview_media' && payload.kind === 'moment_image') {
              window.__momentImageRequests.push(payload);
              if (payload.index === 0) return {result:{notice:'本机仅有缩略图'}};
              await new Promise(resolve => { window.__showFullMoment = resolve; });
              return {result:{url:full, notice:''}};
            }
            const response = await invoke(action, payload);
            if (action === 'state') response.result.library.assets_revision = 'test-snapshot';
            if (action === 'account_assets' && payload.kind === 'moments') {
              response.result.posts = [{
                id: 'synthetic-photos', author: 'synthetic', create_time: 1800000000,
                image_count: 2, thumbnails: [window.__image, thumbnail],
                thumbnail_refs: [{row:'100', index:0, key:'first'}, {row:'100', index:3, key:'second'}],
              }];
            }
            return response;
          };
        }""", [thumbnail, full])
        page.wait_for_function("()=>window.__wce.state.library.assets_revision==='test-snapshot'")
        page.locator('#nav-moments').click()

        feed = page.locator('.moments-preview-grid')
        second = feed.get_by_role('button', name='放大朋友圈图片 2', exact=True)
        expect(second).to_be_visible()
        self.assertEqual(page.evaluate('window.__momentImageRequests'), [])
        second.click()
        dialog = page.get_by_role('dialog', name='图片预览', exact=True)
        image = dialog.get_by_alt_text('放大预览', exact=True)
        expect(image).to_have_attribute('src', thumbnail)
        expect(dialog.get_by_role('status')).to_have_text('正在读取本机高清图…')
        page.wait_for_function('() => typeof window.__showFullMoment === "function"')
        self.assertEqual(page.evaluate('window.__momentImageRequests'), [
            {'kind':'moment_image', 'assetsRevision':'test-snapshot', 'row':'100', 'index':3, 'key':'second'},
        ])
        page.evaluate('window.__showFullMoment()')
        expect(image).to_have_attribute('src', full)
        expect(dialog.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
        expect(dialog).to_have_attribute('data-dialog-trigger-shape', '')
        expect(page.locator('.moect-page-blur[data-state=open]')).to_have_count(1)
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        expect(second).to_be_focused()
        first = feed.get_by_role('button', name='放大朋友圈图片 1', exact=True)
        first.click()
        expect(dialog.get_by_role('status')).to_have_text('本机仅有缩略图')
        expect(image).to_have_attribute('src', page.evaluate('window.__image'))
        self.assertEqual(errors, [])

    def test_moments_preview_and_offline_body_comments_use_preset_faces(self):
        page, errors = self.app()
        page.evaluate('''() => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='account_assets')response.result.posts=[{id:'face-post',text:'动态[捂脸][囧]',author:'synthetic',create_time:1800000000}];
            return response;
          };
          window.__wce.setTab('moments');
        }''')
        page.wait_for_function('() => document.querySelectorAll("img.moect-inline-face").length===2')
        page.wait_for_function('() => Array.from(document.querySelectorAll("img.moect-inline-face")).every(image=>image.complete&&image.naturalWidth>0)')
        self.assertEqual(errors, [])
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            data={'category':'moments','name':'合成朋友圈','owner':{'name':'合成用户'},'exported_at':'2026-11-10',
                  'items':[{'id':'1','author':'synthetic','text':'动态[捂脸][囧] [未知] https://example.com/[微笑] <script>unsafe</script>',
                            'comments':[{'uid':'commenter','name':'评论者','text':'回复[庆祝][抠鼻]'}]}]}
            write_collection(root, ASSETS, data)
            context=self.browser.new_context();self.addCleanup(context.close)
            offline=context.new_page();external=[];archive_errors=[]
            offline.on('pageerror', lambda error: archive_errors.append(str(error)))
            offline.on('request', lambda request: external.append(request.url) if request.url.startswith(('http:', 'https:')) else None)
            offline.goto((root/'index.html').as_uri())
            offline.wait_for_function('() => document.querySelectorAll("img.moect-inline-face").length===4')
            offline.wait_for_function('() => Array.from(document.querySelectorAll("img.moect-inline-face")).every(image=>image.complete&&image.naturalWidth>0)')
            self.assertEqual(offline.locator('.comment-text img.moect-inline-face').count(),2)
            self.assertIn('<script>unsafe</script>',offline.locator('#items').inner_text())
            offline.get_by_alt_text('[囧]',exact=True).click()
            self.assertFalse(offline.get_by_role('dialog',name='图片预览',exact=True).is_visible())
            offline.locator('#query').fill('[捂脸]')
            self.assertEqual(offline.locator('article.post').count(),1)
            offline.locator('#query').fill('不存在的正文')
            self.assertEqual(offline.locator('article.post').count(),0)
            offline.locator('#query').fill('')
            # Reject tampered external/traversing registry entries instead of fetching them.
            offline.evaluate('''() => {
              window.MoectInlineFaces['[捂脸]']='https://example.invalid/face.png';
              window.MoectInlineFaces['[囧]']='../outside.png';
              const target=document.createElement('div');target.id='tampered';document.body.append(target);
              MoectFaces.append(target,'[捂脸][囧]');
            }''')
            self.assertEqual(offline.locator('#tampered').inner_text(),'[捂脸][囧]')
            self.assertEqual(offline.locator('#tampered img').count(),0)
            self.assertEqual(external,[])
            self.assertEqual(archive_errors,[])

    def test_pages_fill_wide_windows_and_settings_pair_cards(self):
        page, errors=self.app(viewport={'width':2000,'height':1100})
        page.evaluate('''()=>{
          const invoke=window.pywebview.api.invoke;
          const names=['鸢尾紫','晴空蓝','青瓷青','松叶绿','暖栗棕','蔷薇粉','朱砂红','雾山灰'];
          const colors=['#7456c8','#3466ba','#007486','#386c4c','#a15417','#a34076','#b72f43','#536670'];
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='state'||action==='settings')response.result.accents=names.map((name,i)=>({id:i===0?'violet':'accent-'+i,name,color:colors[i]}));
            return response;
          };
        }''')
        page.wait_for_function('()=>window.__wce.state.accents.length===8')
        output=ROOT.parents[1]/'outputs/nov14';output.mkdir(parents=True,exist_ok=True)
        for tab in ('moments','stickers'):
            page.evaluate('(tab)=>window.__wce.setTab(tab)',tab)
            shell=page.locator('.asset-page');shell.wait_for()
            refresh=page.get_by_role('button',name='刷新资源快照',exact=True)
            self.assertGreater(shell.bounding_box()['width'],1700)
            self.assertGreater(refresh.bounding_box()['x'],1700)
            if tab=='moments':
                tutorial=page.get_by_role('button',name='新手教程',exact=True).bounding_box()
                recovery=page.get_by_role('button',name='恢复图片读取',exact=True).bounding_box()
                self.assertLess(tutorial['x'],recovery['x'])
        page.evaluate("window.__wce.setTab('settings')")
        cards=page.locator('.settings-grid > section')
        cards.first.wait_for()
        first,second=cards.nth(0).bounding_box(),cards.nth(1).bounding_box()
        self.assertAlmostEqual(first['y'],second['y'],delta=2)
        self.assertGreater(second['x'],first['x']+first['width'])
        appearance=page.locator('.appearance-card')
        self.assertEqual(appearance.locator('.accent-choice').count(),8)
        expect(page.locator('.storage-summary strong')).to_have_text('2.0 KB')
        heading=appearance.get_by_role('heading',name='外观',exact=True).bounding_box()
        toggle=appearance.get_by_role('button',name='切换到深色',exact=True).bounding_box()
        self.assertAlmostEqual(heading['y']+heading['height']/2,toggle['y']+toggle['height']/2,delta=2)
        self.assertGreater(toggle['x'],heading['x'])
        page.evaluate('()=>document.fonts.ready')
        page.screenshot(path=str(output/'settings-wide.png'))
        page.get_by_title('切换亮暗',exact=True).click()
        page.wait_for_function('()=>document.documentElement.classList.contains("dark")')
        page.screenshot(path=str(output/'settings-wide-dark.png'))
        page.evaluate("window.__wce.setTab('about')")
        self.assertGreater(page.locator('.about-content').bounding_box()['width'],1700)
        page.set_viewport_size({'width':1080,'height':800})
        page.evaluate("window.__wce.setTab('settings')")
        page.screenshot(path=str(output/'settings-normal.png'))
        self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertEqual(errors,[])

    def test_preview_refresh_reconnects_then_reads_new_snapshot_without_losing_chat(self):
        page, errors=self.app()
        page.evaluate('''()=>{
          const invoke=window.pywebview.api.invoke;
          window.__snapshotReady=false;window.__reconnectRequested=false;window.__previewReads=0;window.__previewFilters=[];
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='reconnect'){window.__reconnectRequested=true;return {result:{job:'fresh-snapshot'}}}
            if(action==='state'){
              response.result.library.data_revision=window.__snapshotReady?'after':'before';
              if(window.__reconnectRequested)response.result.tasks=[{id:'fresh-snapshot',kind:'connect',status:window.__snapshotReady?'completed':'running',progress:50,title:'合成重连'}];
            }
            if(action==='qce_preview'){
              window.__previewReads++;
              window.__previewFilters.push(payload.filter);
              response.result.messages[0].richContent={};
              response.result.messages[0].elements=[{textElement:{content:window.__snapshotReady?'新快照消息':'旧快照消息'}}];
            }
            return response;
          };
        }''')
        page.wait_for_function('()=>window.__wce.state.library.data_revision==="before"')
        page.evaluate("window.__wce.showPreview('friend')")
        page.get_by_text('旧快照消息',exact=True).wait_for()
        preview = page.get_by_role('dialog', name='普通好友', exact=True)
        self.select_preview_range(preview)
        search = preview.get_by_placeholder('搜索消息内容...')
        search.fill('保留筛选')
        search.press('Enter')
        page.wait_for_function('()=>window.__previewReads===3')
        applied=page.evaluate('window.__previewFilters.at(-1)')
        page.get_by_role('button',name='刷新',exact=True).click()
        page.wait_for_function('()=>window.__reconnectRequested')
        page.get_by_role('button',name='正在整理',exact=True).wait_for()
        self.assertEqual(page.evaluate('window.__previewReads'),3)
        self.assertEqual(page.get_by_text('正在重新连接并整理微信',exact=True).count(),0)
        page.evaluate('window.__snapshotReady=true')
        page.get_by_text('新快照消息',exact=True).wait_for()
        self.assertEqual(page.evaluate('window.__calls.filter(x=>x==="reconnect").length'),1)
        self.assertEqual(page.evaluate('window.__previewReads'),4)
        self.assertEqual(page.evaluate('window.__previewFilters.at(-1)'),applied)
        self.clear_preview_range(preview)
        page.wait_for_function('()=>window.__previewReads===5')
        cleared=page.evaluate('window.__previewFilters.at(-1)')
        self.assertEqual(cleared['startTime'],0)
        self.assertEqual(cleared['query'],'保留筛选')
        self.assertEqual(cleared['endTime'],0)
        self.assertEqual(page.get_by_text('微信归档已就绪',exact=True).count(),0)
        self.assertEqual(errors,[])

    def test_recovery_help_cancels_without_work_and_remembers_skip_across_pages_and_reload(self):
        page,errors=self.app()
        page.evaluate("window.__wce.setTab('sessions')")
        button=page.get_by_role('button',name='恢复图片读取',exact=True)
        button.click()
        dialog=page.get_by_role('dialog',name='恢复图片前，先在微信做好准备',exact=True)
        dialog.wait_for()
        self.assertNotIn('recover_images',page.evaluate('window.__calls'))
        dialog.get_by_role('checkbox',name='不再提示',exact=True).check()
        dialog.get_by_role('button',name='关闭',exact=True).click()
        dialog.wait_for(state='hidden')
        self.assertNotIn('recover_images',page.evaluate('window.__calls'))
        button.click();dialog.wait_for()
        self.assertFalse(dialog.get_by_role('checkbox',name='不再提示',exact=True).is_checked())
        dialog.get_by_role('button',name='开始恢复',exact=True).click()
        page.wait_for_function('()=>window.__calls.filter(x=>x==="recover_images").length===1')
        dialog.wait_for(state='hidden')
        page.evaluate("window.__wce.setTab('moments')")
        page.get_by_role('button',name='恢复图片读取',exact=True).click();dialog.wait_for()
        dialog.get_by_role('checkbox',name='不再提示',exact=True).check()
        dialog.get_by_role('button',name='开始恢复',exact=True).click()
        page.wait_for_function('()=>window.__calls.filter(x=>x==="recover_images").length===2')
        dialog.wait_for(state='hidden')
        page.evaluate("window.__wce.setTab('sessions')")
        button.click()
        page.wait_for_function('()=>window.__calls.filter(x=>x==="recover_images").length===3')
        self.assertEqual(dialog.count(),0)
        page.reload();page.wait_for_function('()=>window.__ready===true')
        page.evaluate("window.__wce.setTab('sessions')")
        button.click()
        page.wait_for_function('()=>window.__calls.includes("recover_images")')
        self.assertEqual(dialog.count(),0)
        self.assertNotIn('refresh_assets',page.evaluate('window.__calls'))
        self.assertEqual(errors,[])

    def test_normal_reconnect_keeps_start_and_completion_toasts(self):
        page,errors=self.app()
        page.evaluate('''()=>{const invoke=window.pywebview.api.invoke;window.__jobStarted=false;window.__jobReady=false;
          window.pywebview.api.invoke=async(action,payload)=>{
            const response=await invoke(action,payload);
            if(action==='reconnect'){window.__jobStarted=true;return {result:{job:'normal-reconnect'}}}
            if(action==='state'&&window.__jobStarted)response.result.tasks=[{id:'normal-reconnect',kind:'connect',title:'Synthetic reconnect',status:window.__jobReady?'completed':'running',progress:50}];
            return response;};window.__wce.setTab('sessions');}''')
        page.get_by_title('重新连接并整理微信',exact=True).click()
        page.get_by_text('正在重新连接并整理微信',exact=True).wait_for()
        page.evaluate('window.__jobReady=true')
        page.get_by_text('微信归档已就绪',exact=True).wait_for()
        self.assertEqual(errors,[])

    def test_twelve_thousand_sessions_and_tasks_have_bounded_rows_and_avatar_requests(self):
        page, errors=self.app()
        page.evaluate('''()=>{
          const invoke=window.pywebview.api.invoke;
          window.__avatarActive=0;window.__avatarMaximum=0;window.__largeTasks=false;
          const sessions=Array.from({length:12000},(_,i)=>({username:'bulk-'+i,display:'合成会话 '+i,category:'friend',last_time:1800000000,avatar_url:'https://wx.qlogo.cn/fictional-'+i}));
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action==='avatar'){
              window.__avatarActive++;window.__avatarMaximum=Math.max(window.__avatarMaximum,window.__avatarActive);
              await new Promise(resolve=>setTimeout(resolve,35));window.__avatarActive--;
              return {result:{url:window.__image}};
            }
            const response=await invoke(action,payload);
            if(action==='reconnect')return {result:{reload:true}};
            if(action==='sessions')response.result=sessions;
            if(action==='state'&&window.__largeTasks)response.result.tasks=Array.from({length:12000},(_,i)=>({id:'t'+i,title:'合成任务 '+i,kind:'export',category:'sessions',status:'completed',progress:100,created_at:'2026-11-14'}));
            return response;
          };
          window.__wce.setTab('sessions');
        }''')
        page.get_by_title('重新连接并整理微信',exact=True).click()
        page.wait_for_function('()=>window.__wce.sessions.length===12000')
        page.evaluate("window.__wce.chooseItems(Array.from({length:12000},(_,i)=>'bulk-'+i))")
        dialog=page.get_by_role('dialog',name='批量导出聊天记录',exact=True)
        dialog.wait_for()
        self.assertEqual(dialog.get_by_text('合成会话 11999',exact=True).count(),0)
        self.assertEqual(dialog.locator('p').filter(has_text=re.compile(r'^合成会话 \d+$')).count(),100)
        pager=dialog.get_by_role('group',name='所选会话分页',exact=True)
        pager.get_by_role('button',name='下一页',exact=True).click()
        dialog.get_by_text('合成会话 100',exact=True).wait_for()
        page.wait_for_function('()=>window.__avatarMaximum>0')
        self.assertLessEqual(page.evaluate('window.__avatarMaximum'),2)
        dialog.get_by_role('button',name='开始批量导出',exact=True).click()
        page.wait_for_function('()=>window.__payloads.length===1')
        self.assertEqual(page.evaluate('window.__payloads[0].sessions.length'),12000)
        page.evaluate("window.__largeTasks=true;window.__wce.setTab('tasks')")
        page.wait_for_function('()=>window.__wce.state.tasks.length===12000')
        page.get_by_role('group',name='任务分页',exact=True).wait_for()
        self.assertLessEqual(page.get_by_title('删除记录',exact=True).count(),100)
        self.assertEqual(errors,[])

    def test_offline_emoji_uses_one_image_lightbox_and_direct_page_jump(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = Archive(fixture(root/'db', count=1601))
            try:
                original = list(archive.messages(SESSION))
                original[-1].update(kind='emoji', text='[动画表情]', resources=[
                    {'kind':'image','status':'available','role':'main','path':'main.png'},
                    {'kind':'image','status':'available','role':'thumbnail','path':'thumb.png'}])
                output = root/'output';output.mkdir()
                with patch.object(archive, 'messages', return_value=iter(original)), patch.object(ResourceStore, 'enrich', side_effect=lambda message: dict(message)):
                    result = export_session(archive, archive.sessions()[0], {'format':'html','includeAvatars':False}, output, ASSETS, lambda _: None, lambda: None)
                folder = Path(result['path']).parent
                (folder/'main.png').write_bytes(PNG);(folder/'thumb.png').write_bytes(PNG)
                context = self.browser.new_context()
                try:
                    page = context.new_page();errors=[]
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(Path(result['path']).as_uri())
                    page.wait_for_function('() => !reading && total===1601')
                    self.assertEqual(page.locator('#messages img.emoji').count(), 1)
                    before = page.url
                    page.get_by_alt_text('表情', exact=True).click()
                    self.assertTrue(page.get_by_role('dialog', name='图片预览', exact=True).is_visible())
                    self.assertEqual(page.url, before)
                    page.keyboard.press('Escape')
                    jump = page.get_by_label('跳转页码', exact=True)
                    self.assertTrue(jump.is_visible())
                    self.assertLessEqual(jump.bounding_box()['width'], 54)
                    numbers, controls = page.locator('#pagination').bounding_box(), page.locator('#page-jump-controls').bounding_box()
                    self.assertGreaterEqual(controls['x'], numbers['x'] + numbers['width'])
                    self.assertAlmostEqual(controls['y'], numbers['y'], delta=2)
                    page.evaluate('total=19*80;renderPagination()')
                    self.assertFalse(jump.is_visible())
                    page.evaluate('total=20*80;renderPagination()')
                    self.assertTrue(jump.is_visible())
                    page.evaluate('total=1601;renderPagination()')
                    page.get_by_label('跳转页码', exact=True).fill('2')
                    page.get_by_role('button', name='跳转', exact=True).click()
                    page.wait_for_function('() => !reading && page===1')
                    self.assertEqual(page.locator('#messages .row').count(), 80)
                    page.get_by_label('跳转页码', exact=True).fill('99999')
                    page.get_by_role('button', name='跳转', exact=True).click()
                    expect(page.locator('#page-jump-error')).to_have_text('请输入有效页码')
                    page.locator('#search').fill('unmatched-synthetic-filter')
                    page.get_by_role('button', name='筛选', exact=True).click()
                    page.wait_for_function('() => !reading && total===0')
                    self.assertFalse(jump.is_visible())
                    self.assertEqual(errors, [])
                finally:
                    context.close()
            finally:
                archive.close()
