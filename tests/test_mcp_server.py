"""Exercise the real stdio transport against a synthetic local snapshot."""
import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.test_core import SESSION, fixture


class McpServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.config=self.root/'config.json'
        library=fixture(self.root/'snapshot', count=18)
        self.config.write_text(json.dumps({'library':library},ensure_ascii=False),encoding='utf-8')

    def parameters(self,*args):
        binary=os.environ.get('MOECT_TEST_MCP_EXE')
        entry=Path(__file__).resolve().parents[1]/'mcp_server.py'
        return StdioServerParameters(command=binary or sys.executable,
            args=[*([str(entry)] if not binary else []),'--data-dir',str(self.root),*args])

    @asynccontextmanager
    async def connect(self,*args):
        with (self.root/'stderr.log').open('w+',encoding='utf-8') as log:
            async with stdio_client(self.parameters(*args),errlog=log) as (reader,writer), ClientSession(reader,writer) as client:
                await client.initialize()
                yield client
            log.seek(0)
            self.assertNotIn('Traceback',log.read())

    async def test_lists_searches_and_pages_without_writing_snapshot_settings(self):
        contents=self.config.read_bytes()
        async with self.connect() as client:
            tools=(await client.list_tools()).tools
            self.assertEqual({tool.name for tool in tools},{'list_conversations','read_messages'})
            self.assertTrue(all(tool.annotations.readOnlyHint and not tool.annotations.openWorldHint for tool in tools))

            listing=await client.call_tool('list_conversations',{'query':'测试群'})
            self.assertFalse(listing.isError,listing)
            self.assertEqual(listing.structuredContent['conversations'][0]['session_id'],SESSION)

            seen=[]
            cursor=None
            while True:
                page=await client.call_tool('read_messages',{'session_id':SESSION,'cursor':cursor,'limit':5})
                self.assertFalse(page.isError,page)
                rows=page.structuredContent['messages']
                self.assertEqual(sorted(row['time'] for row in rows),[row['time'] for row in rows])
                self.assertEqual(set(rows[0]),{'message_id','time','sender','kind','text','text_truncated'})
                seen.extend(row['message_id'] for row in rows)
                cursor=page.structuredContent['next_cursor']
                if not cursor:
                    break
                self.assertLess(len(seen),18)
            self.assertEqual(sorted(map(int,seen)),list(range(1,19)))

            search=await client.call_tool('read_messages',{'session_id':SESSION,'query':'压缩关键词',
                'start':'2027-01-15T16:00:03+08:00','end':'2027-01-15T08:00:03Z'})
            self.assertFalse(search.isError,search)
            self.assertEqual([row['text'] for row in search.structuredContent['messages']],['压缩关键词'])

            page=await client.call_tool('read_messages',{'session_id':SESSION,'limit':3})
            invalid=await client.call_tool('read_messages',{'session_id':SESSION,'query':'different',
                'cursor':page.structuredContent['next_cursor']})
            self.assertTrue(invalid.isError)
        self.assertEqual(self.config.read_bytes(),contents)

    async def test_explicit_scope_blocks_other_conversations(self):
        async with self.connect('--session','another-session') as client:
            listing=await client.call_tool('list_conversations')
            self.assertFalse(listing.isError,listing)
            self.assertEqual(listing.structuredContent['conversations'],[])
            found=await client.call_tool('read_messages',{'session_id':SESSION})
            self.assertTrue(found.isError)
            self.assertIn('未授权',found.content[0].text)
