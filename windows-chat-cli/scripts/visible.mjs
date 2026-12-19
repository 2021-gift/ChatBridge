#!/usr/bin/env node
import { spawn } from 'node:child_process';

const NODE = process.env.QQCLI_NODE || process.execPath;
const DSH_SERVER = process.env.QQCLI_DSH_SERVER || 'C:\\Tools\\DshComputerUse\\mcp\\server.mjs';
const PROTOCOL_VERSION = '2025-03-26';

function parseFrame(buffer) {
  const boundary = buffer.indexOf('\r\n\r\n');
  if (boundary < 0) {
    if (buffer.length > 8192) throw new Error('Invalid header');
    return null;
  }
  const header = buffer.subarray(0, boundary).toString('ascii');
  const match = /^Content-Length:\s*(\d+)\s*$/im.exec(header);
  if (!match) throw new Error('DSH returned an invalid MCP frame');
  const length = Number(match[1]);
  if (!Number.isSafeInteger(length) || length > 16 * 1024 * 1024) throw new Error('Invalid frame size');
  const start = boundary + 4;
  if (buffer.length < start + length) return null;
  return { message: JSON.parse(buffer.subarray(start, start + length).toString('utf8')), rest: buffer.subarray(start + length) };
}

class McpClient {
  constructor() {
    this.child = spawn(NODE, [DSH_SERVER], { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
    this.buffer = Buffer.alloc(0);
    this.nextId = 1;
    this.pending = new Map();
    this.child.stdout.on('data', chunk => {
      this.buffer = Buffer.concat([this.buffer, chunk]);
      try {
        let frame;
        while ((frame = parseFrame(this.buffer))) {
          this.buffer = frame.rest;
          const id = frame.message?.id;
          if (id !== undefined && this.pending.has(id)) {
            const pending = this.pending.get(id);
            this.pending.delete(id);
            clearTimeout(pending.timer);
            if (frame.message.error) pending.reject(new Error(frame.message.error.message ?? 'DSH MCP error'));
            else pending.resolve(frame.message.result);
          }
        }
      } catch (error) {
        this.failAll(error);
      }
    });
    this.child.stderr.resume();
    this.child.on('error', error => this.failAll(error));
    this.child.on('exit', code => {
      if (this.pending.size) this.failAll(new Error(`DSH server exited (${code})`));
    });
  }

  failAll(error) {
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(error);
    }
    this.pending.clear();
  }

  request(method, params = {}) {
    const id = this.nextId++;
    const payload = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id, method, params }), 'utf8');
    const frame = Buffer.concat([Buffer.from(`Content-Length: ${payload.length}\r\n\r\n`, 'ascii'), payload]);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Timed out waiting for DSH method ${method}`));
      }, 20000);
      this.pending.set(id, { resolve, reject, timer });
      this.child.stdin.write(frame, error => {
        if (error) {
          clearTimeout(timer);
          this.pending.delete(id);
          reject(error);
        }
      });
    });
  }

  notify(method, params = {}) {
    const payload = Buffer.from(JSON.stringify({ jsonrpc: '2.0', method, params }), 'utf8');
    this.child.stdin.write(Buffer.concat([Buffer.from(`Content-Length: ${payload.length}\r\n\r\n`, 'ascii'), payload]));
  }

  async call(tool, args = {}) {
    const result = await this.request('tools/call', { name: tool, arguments: args });
    if (result?.isError) throw new Error(result.content?.map(c => c.text ?? '').join('\n') || `DSH call failed: ${tool}`);
    const text = result?.content?.find(c => c.type === 'text')?.text;
    if (!text) throw new Error(`DSH returned no text for ${tool}`);
    try { return JSON.parse(text); }
    catch { return { text }; }
  }

  async start() {
    await this.request('initialize', {
      protocolVersion: PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: 'qqcli', version: '1.0.0' }
    });
    this.notify('notifications/initialized');
  }

  close() {
    try { this.child.stdin.end(); } catch {}
    setTimeout(() => { if (!this.child.killed) this.child.kill(); }, 300).unref();
  }
}

import {execFileSync} from 'node:child_process';
const [app,verb]=process.argv.slice(2);
const profiles={
 wechat:['Weixin',1342,971,470,113,1320,730,486,73],
 wxwork:['WXWork',2566,1534,470,95,2290,1210,489,45],
 dingtalk:['DingTalk',1829,1440,802,143,1815,1100,871,72]
};
const client=new McpClient();
try{
 const [exe,width,height,left,top,right,bottom,hx,hy]=profiles[app];
 const frame=app==='wechat'&&verb==='history-frame'&&process.env.CHATBRIDGE_EXPECT_HWND&&process.env.CHATBRIDGE_EXPECT_PID;
 if(!frame&&!['check','read'].includes(verb))throw Error('Use check or read');
 const ids=frame?[Number(process.env.CHATBRIDGE_EXPECT_PID)]:execFileSync('powershell.exe',['-NoProfile','-Command','Get-Process '+exe+' -ErrorAction SilentlyContinue | ForEach-Object {$_.Id};exit 0'],{encoding:'utf8',windowsHide:true,timeout:8000}).trim().split(/\s+/).map(Number);
 await client.start();
 const ws=(await client.call('windows_computer_use_list_windows')).windows;
 const matches=ws.filter(w=>ids.includes(w.processId)&&!w.minimized&&Math.abs(w.boundingBox.width-width)<6&&Math.abs(w.boundingBox.height-height)<6);
 if(matches.length!==1)throw Error('Open the chat in the tested window size: '+width+'x'+height);
 const w=matches[0],b=w.boundingBox;
 if(process.env.CHATBRIDGE_EXPECT_HWND && String(w.nativeWindowHandle)!==process.env.CHATBRIDGE_EXPECT_HWND)throw Error('Window changed');
 const o=await client.call('windows_computer_use_ocr',{nativeWindowHandle:w.nativeWindowHandle,language:'zh-Hans',includeScreenshot:false});
 if(!o.ok)throw Error('OCR failed');
 const all=o.lines.map(({text,boundingBox:r})=>({text,x:r.x-b.x,y:r.y-b.y,width:r.width,height:r.height}));
 const headers=all.filter(l=>Math.abs(l.x-hx)<22&&Math.abs(l.y-hy)<16&&l.height>=17&&l.text.trim());
 if(headers.length!==1||!all.some(l=>l.x>110&&l.x<left&&l.y>110))throw Error('Layout unconfirmed');
 const [header]=headers;
 const lines=all.filter(l=>l.x>=left&&l.x+l.width<=right&&l.y>=top&&l.y+l.height<=bottom&&/[\p{L}\d]/u.test(l.text)).sort((a,b)=>a.y-b.y||a.x-b.x);
 if(!frame&&!lines.length)throw Error('No visible text');
 const result={ok:true,app,source:'visible_ocr',count:lines.length};
 if(frame)result.viewport_top=top;
 if(verb!=='check')Object.assign(result,{title:header.text,lines:frame?lines:lines.map(l=>l.text)});
 console.log(JSON.stringify(result));
 }catch(e){
 const reason={'Window changed':'window_changed','Layout unconfirmed':'layout_unconfirmed',
   'No visible text':'no_visible_text'}[e.message];
 console.log(JSON.stringify({ok:false,error:typeof reason==='string'?reason:'ocr_failed'}));
 process.exitCode=4;
}finally{client.close()}
