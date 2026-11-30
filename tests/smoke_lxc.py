"""Browser smoke test of LXC Summary; mocked ExtJS and API, not a live PVE server."""
from pathlib import Path
from playwright.sync_api import sync_playwright
root=Path(__file__).resolve().parents[1]
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path='/usr/bin/chromium',args=['--no-sandbox'])
    page=browser.new_page(viewport={'width':1920,'height':900})
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.set_content('<body style="background:#252525;color:#ddd;font-family:Arial"><main id="root"></main></body>')
    page.evaluate('''() => {
      window.sample={scope:'lxc',vmid:201,version:1,status:'running',timestamp:Date.now()/1000,cpu:{model:'Xeon',cores:4,capacity:4,usage:42,threads:[0,1,2,3,22,23,24,25].map(i=>({id:i,socket:0,core:i%22,usage:null,mhz:null}))},memory:{total:64*2**30,current:24*2**30,used:16*2**30,cache:8*2**30,free:40*2**30,swap_used:0,swap_total:8*2**30},gpus:[{vendor:'NVIDIA',name:'RTX 3090',bus:'0000:03:00.0',driver:'test',usage:null,device_usage:97,vram_used:8192,vram_total:24576,temp:54,fan:56,power:168,power_limit:390,shared:true,compute_only:true}],gpu_timestamp:1};
      window.summaries=[];window.urls=[];window.Ext={onReady:fn=>fn(),ComponentQuery:{query:q=>{if(q==='pveLxcSummary')throw new Error('Unknown xtype in test');return q==='pveGuestSummary'?window.summaries:[]}},create:(name,opts)=>{const root=document.createElement('div');root.innerHTML=opts.html;root.style.height=opts.height+'px';root.style.overflow='hidden';const events={};return {body:{dom:root},rendered:true,isVisible:()=>true,getHeight:()=>root.offsetHeight,setHeight:h=>{root.style.height=h+'px';if(events.resize)events.resize();},on:(name,fn)=>events[name]=fn,events,root}},Ajax:{request:opts=>{urls.push(opts.url);opts.callback(opts,true,{responseText:JSON.stringify({data:window.sample})})}}};
      window.attempts=0; const make=(type,id)=>({rendered:true,isVisible:()=>true,getComponent(){return this.panel},pveSelNode:{data:{node:'pve',type,vmid:id,template:'0'}},insert(i,p){if(++window.attempts===1)throw new Error('Transient insertion failure');this.panel=p;document.querySelector('#root').appendChild(p.root);p.events.afterrender();window.panel=p;}});
      summaries.push(make('lxc',201),make('qemu',202));
    }''')
    page.add_script_tag(path=str(root/'src/dashboard.js'))
    assert page.evaluate('PVEHardwareMonitor.version')=='0.2.3'
    assert page.evaluate('PVEHardwareMonitor.diagnostics()[0].lastError')=='Error: Transient insertion failure'
    page.locator('.phm-ct-cores .phm-core').first.wait_for()
    assert page.evaluate('attempts')==2
    assert page.evaluate('PVEHardwareMonitor.diagnostics()[0].attached')
    assert page.evaluate('PVEHardwareMonitor.diagnostics()[0].lastError') is None
    assert page.locator('.phm-card').count()==3
    assert page.locator('.phm-ct-cores .phm-core').count()==4
    assert page.locator('.phm-ct-cores .phm-row').count()==8
    assert 'GPU Usage (shared device)' in page.locator('.phm-gpu-card').inner_text()
    assert '97.0%' in page.locator('.phm-gpu-card').inner_text()
    assert page.get_by_text('CPU 22',exact=True).count()==1
    assert page.locator('.phm-cpu').inner_text().count('42.0%')==2
    assert 'Per-thread container utilization: Not supported' in page.locator('.phm-cpu').inner_text()
    page.evaluate("sample.cpu.per_thread_status='ready';sample.cpu.threads.forEach((t,i)=>{t.usage=[0,30,56,97,12,1,2,3][i];t.core_index=t.core})")
    page.wait_for_function("document.querySelector('.phm-ct-cores').textContent.includes('97.0%')")
    assert page.locator('.phm-ct-cores .phm-fill').count()==8
    assert page.locator('.phm-ct-cores .phm-fill').nth(6).count()==1
    assert page.locator('.phm-ct-cores [aria-valuenow="97"]').count()==1
    assert 'Per-thread CPU time' in page.locator('.phm-cpu').inner_text()
    assert '24.00 GiB' in page.locator('.phm-memory-card').inner_text()
    assert '8.00 GiB / 24.00 GiB' in page.locator('.phm-gpu-card').inner_text()
    assert 'Shared device sensors, not container consumption' in page.locator('.phm-gpu-card').inner_text()
    assert page.evaluate('urls.every(u=>u==="/api2/json/nodes/pve/hardware-monitor-lxc?vmid=201")')
    page.wait_for_function('''() => {const cards=[...document.querySelectorAll('.phm-grid > .phm-card')].map(e=>e.getBoundingClientRect());return cards.length===3 && cards.every(r=>Math.abs(r.top-cards[0].top)<1 && Math.abs(r.bottom-cards[0].bottom)<1)}''')
    page.evaluate("window.Proxmox={defaultLang:'pt_BR'}")
    page.wait_for_function("document.querySelector('.phm-cpu').textContent.includes('CPU do container')")
    assert 'Não suportado' in page.locator('.phm-gpu-card').inner_text()
    page.evaluate('sample.gpus=[];sample.gpu_timestamp++')
    page.wait_for_function("document.querySelector('.phm-gpu-card').textContent.includes('Nenhuma GPU mapeada detectada')")
    assert page.locator('.phm-card').count()==3
    page.evaluate('sample.vmid=999')
    page.wait_for_function("document.querySelector('.phm-status').textContent.includes('dados inválidos')")
    assert page.locator('.phm-card').count()==0
    page.evaluate('window.panel.events.destroy()')
    assert not errors,errors
    browser.close()
print('LXC browser mock smoke test passed: three cards, CT scope, PT-BR, no GPU, VM exclusion and mismatched VMID.')
