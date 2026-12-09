// Exercise the public template's ticker controller with simulated mouse and touch input.
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const {JSDOM} = require('jsdom');
const template = fs.readFileSync(path.join(__dirname,'../../publisher/templates/map.html'),'utf8');
const start = template.indexOf('(function initTickerPreview()');
const code = template.slice(start, template.indexOf('  })();',start)+7);
const dom = new JSDOM('<section id="ticker-preview" hidden><button>X</button><div class="ticker-preview__body"></div></section><div id="ticker-scroll"><a class="md-ticker__item" data-signal="old" href="?signal=old">Archive</a><a class="md-ticker__item" data-signal="live" href="?signal=live">Live</a><a class="md-ticker__item" href="articles/news.html">Article</a></div>',{runScripts:'outside-only',url:'https://example.test/'});
const w=dom.window,d=w.document,[old,live,article]=d.querySelectorAll('a'),tray=d.querySelector('section');
let resolve, opened;
Object.assign(w,{matchMedia:()=>({matches:true}),idxForSignal:s=>s==='live'?0:null,
 RAW:[{title:'Live'},{title:'Archive'}],pinFromArchive:()=>new Promise(r=>resolve=r),
 buildPopup:m=>'<button data-view-event>'+m.title+'</button>',showSignal:(i,o)=>opened=[i,o.trigger]});
w.eval(code);
const pointer=(el,type,input)=>{const e=new w.Event(type,{bubbles:true});e.pointerType=input;el.dispatchEvent(e);};
const wait=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
 pointer(live,'pointerover','touch');await wait(170);assert.ok(tray.hidden);
 pointer(live,'pointerover','mouse');await wait(170);assert.equal(tray.querySelector('[data-view-event]').textContent,'Live');
 pointer(live,'pointerout','mouse');pointer(tray,'pointerenter','mouse');await wait(250);assert.ok(!tray.hidden);
 tray.querySelector('[data-view-event]').click();assert.deepEqual(opened,[0,live]);
 old.click();live.click();resolve(1);await wait(0);assert.equal(tray.querySelector('[data-view-event]').textContent,'Live');
 tray.querySelector('button').click();assert.ok(tray.hidden);assert.equal(d.activeElement,live);assert.equal(w.location.search,'');
 article.click();assert.equal(tray.querySelector('a').pathname,'/articles/news.html');
 d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));assert.ok(tray.hidden);
 console.log('PASS: desktop hover, touch tap, archive race, article, View event, close and focus restoration');
 dom.window.close();
})().catch(e=>{console.error(e);process.exitCode=1;});
