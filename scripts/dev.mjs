#!/usr/bin/env node
// scripts/dev.mjs — SmartLife BY:ライブ-предпросмотр docs/ + watcher изменений в реальном времени.
// Только встроенные модули Node.js (npm install не требуется).
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';

const ROOT = process.cwd();
const DOCS = path.join(ROOT, 'docs');
const PORT = Number(process.env.PORT || 5500);
const HOST = '127.0.0.1';
const WATCH_DIRS = ['docs', 'backend', 'bot', 'shared', 'data', 'tests', 'scripts'];
const IGNORE = new Set(['node_modules', '.git', '__pycache__', '.pytest_cache', '.venv', 'venv', '.env']);

const clients = new Set();
const changes = [];
function shouldIgnore(fp) {
  return path.relative(ROOT, fp).split(path.sep).some(p => IGNORE.has(p));
}
function record(ev, fp) {
  if (shouldIgnore(fp)) return;
  const rel = path.relative(ROOT, fp);
  const entry = { t: new Date().toISOString(), event: ev, file: rel };
  changes.unshift(entry);
  if (changes.length > 200) changes.pop();
  console.log(`[${new Date().toLocaleTimeString()}] ${ev.padEnd(9)} ${rel}`);
  const msg = `data: ${JSON.stringify(entry)}\n\n`;
  for (const c of clients) { try { c.write(msg); } catch (_) { clients.delete(c); } }
}
function watchDir(dir) {
  try { fs.watch(dir, { recursive: true }, (et, fn) => { if (fn) record(et, path.join(dir, fn)); }); }
  catch (e) { console.warn('[watcher]', dir, e.message); }
}
for (const d of WATCH_DIRS) watchDir(path.join(ROOT, d));

const MIME = { '.html':'text/html; charset=utf-8', '.css':'text/css; charset=utf-8', '.js':'application/javascript; charset=utf-8', '.json':'application/json; charset=utf-8', '.svg':'image/svg+xml', '.ico':'image/x-icon', '.png':'image/png', '.jpg':'image/jpeg', '.webmanifest':'application/manifest+json; charset=utf-8' };
const LR = `<script>(function(){var es=new EventSource('/events');es.onmessage=function(e){try{var d=JSON.parse(e.data);if(d&&(d.event==='change'||d.event==='add'||d.event==='rename'||d.event==='delete')){setTimeout(function(){location.reload();},400);}}catch(_){}};es.onerror=function(){es.close();setTimeout(function(){location.reload();},2000);}})();</script>`;
const server = http.createServer((req,res)=>{
  let url; try { url=new URL(req.url,'http://'+HOST+':'+PORT); } catch(_){res.writeHead(400);res.end('bad');return;}
  if (url.pathname==='/events') {
    res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache,no-transform','Connection':'keep-alive','Access-Control-Allow-Origin':'*','X-Accel-Buffering':'no'});
    res.write(': connected\n\n');
    clients.add(res);
    changes.slice(0,40).reverse().forEach(c=>res.write('data: '+JSON.stringify(c)+'\n\n'));
    req.on('close',()=>clients.delete(res)); req.on('error',()=>clients.delete(res)); return;
  }
  if (url.pathname==='/api/changes') {
    res.writeHead(200,{'Content-Type':'application/json; charset=utf-8'});
    res.end(JSON.stringify({ok:true,count:changes.length,changes:changes.slice(0,60)})); return;
  }
  let fp = path.join(DOCS, url.pathname==='/'?'index.html':url.pathname);
  const pref = DOCS+path.sep;
  if (fp!==DOCS && !fp.startsWith(pref)) { res.writeHead(403); res.end('forbid'); return; }
  fs.stat(fp,(err,st)=>{
    if (err || !st.isFile()) fp=path.join(DOCS,'index.html');
    const ext=path.extname(fp).toLowerCase();
    fs.readFile(fp,(err,data)=>{
      if (err) { res.writeHead(404); res.end('not found'); return; }
      let content=data;
      if (ext==='.html') content=Buffer.concat([data,Buffer.from(LR,'utf-8')]);
      res.writeHead(200,{'Content-Type':MIME[ext]||'application/octet-stream','Cache-Control':'no-cache'});
      res.end(content);
    });
  });
});
server.listen(PORT,HOST,()=>{
  console.log('\n==========================================================================');
  console.log('[SmartLife] Live-preview: http://'+HOST+':'+PORT+'/');
  console.log('[SmartLife] Watching: '+WATCH_DIRS.join(', '));
  console.log('[SmartLife] История изменений: http://'+HOST+':'+PORT+'/api/changes');
  console.log('[SmartLife] Ctrl+C — остановка.\n==========================================================================\n');
});
process.on('SIGINT',()=>{console.log('\n[SmartLife] Остановка...');server.close();process.exit(0);});
process.on('uncaughtException',e=>console.error('[SmartLife] Ошибка:',e.message));

