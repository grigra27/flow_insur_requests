(() => {
 const form=document.getElementById('mail-editor');
 // Grow the original textarea in place, preserving its form value and selection.
 const expanded=new Set();
 const fit=field=>{
   field.style.height='auto';
   field.style.height=(field.scrollHeight+field.offsetHeight-field.clientHeight)+'px';
 };
 form.querySelectorAll('button[data-expand]').forEach(button=>{
   const field=document.getElementById(button.dataset.expand);
   button.hidden=false;
   button.addEventListener('click',()=>{
     if(expanded.has(field)){
       expanded.delete(field);
       field.style.removeProperty('height');
     }else{
       expanded.add(field);
       fit(field);
     }
     button.setAttribute('aria-expanded',String(expanded.has(field)));
     button.textContent=expanded.has(field)?'Свернуть текст':'Развернуть текст';
   });
   field.addEventListener('input',()=>{if(expanded.has(field))fit(field)});
 });
 window.addEventListener('resize',()=>expanded.forEach(field=>{if(field.offsetWidth)fit(field)}));
 const choices=Array.from(form.querySelectorAll('input[name="company"]:enabled'));
 const search=form.querySelector('#mail-search');
 const companies=Array.from(form.querySelectorAll('.company'));
 const clear=form.querySelector('#clear');
 const select=form.querySelector('#select-ready');
 const filter=()=>{
   const query=search?.value.trim().toLowerCase()||'';
   let matches=0;
   companies.forEach(section=>{
     const match=section.querySelector('.company-name').textContent.toLowerCase().includes(query);
     if(match)matches++;
     // A selected address must stay visible and editable during filtering.
     section.hidden=!match&&!section.classList.contains('chosen');
   });
   document.getElementById('no-matches').hidden=!query||matches>0;
   select.disabled=!choices.some(el=>el.dataset.ready==='1'&&!el.checked&&!el.closest('section').hidden);
   select.textContent=query?'Выбрать найденные с адресами':'Выбрать все доступные с адресами';
 };
 // Mirror the editor's address comparison for display only. Validation stays on the server.
 const addresses=raw=>raw.split(/[,;]/).map(value=>value.trim()).filter(Boolean);
 // Use this variant's approved contacts only. Names never enter the submitted fields.
 const updateNames=[];
 form.querySelectorAll('.mail-fields datalist').forEach(list=>{
   const names=new Map(Array.from(list.options,option=>[option.value.toLowerCase(),option.getAttribute('label')]));
   list.closest('.variant').querySelectorAll('input[data-original]').forEach(field=>{
     const target=field.closest('label').querySelector('.contact-labels');
     const refresh=()=>{
       const values=addresses(field.value);
       target.textContent=values.map(address=>{
         const name=names.get(address.toLowerCase());
         return name && values.length>1 ? name+' · '+address : name;
       }).filter(Boolean).join('\n');
     };
     field.addEventListener('input',refresh);
     field.addEventListener('change',refresh);
     updateNames.push(refresh);
   });
 });
 window.addEventListener('pageshow',()=>updateNames.forEach(refresh=>refresh()));
 const reasons=Array.from(form.querySelectorAll('.mail-reason'),label=>{
   const fields=Array.from(label.closest('.variant').querySelectorAll('[data-original]'));
   return {label, fields, input:label.querySelector('input'), hint:label.querySelector('.muted'),
     choice:label.closest('.company').querySelector('[name=company]')};
 });
 const showReasons=()=>{
   const companiesByAddress=new Map();
   const selected=[];
   for(const row of reasons){
     row.input.required=false;
     if(!row.choice.checked)continue;
     // The same address on two items of one company is not a shared recipient.
     const current=row.fields.map(field=>addresses(field.value));
     const keys=current.flat().map(value=>value.toLowerCase());
     for(const key of keys){
       if(!companiesByAddress.has(key))companiesByAddress.set(key,new Set());
       companiesByAddress.get(key).add(row.choice.value);
     }
     const changed=row.fields.some((field,i)=>current[i].join(',')!==addresses(field.dataset.original).join(','));
     selected.push({row,keys,changed});
   }
   for(const {row,keys,changed} of selected){
     const shared=keys.some(key=>companiesByAddress.get(key).size>1);
     const needsReason=shared||changed||!row.fields[0].dataset.original;
     row.label.hidden=!needsReason;
     row.input.disabled=!needsReason;
     row.input.required=needsReason;
     row.hint.textContent=shared?'один адрес указан для разных компаний':'только для этого письма';
   }
 };
 const update=()=>{
   const count=choices.filter(el=>el.checked).length, letters=count*Number(form.dataset.letters);
   choices.forEach(el=>{
     const section=el.closest('section');
     section.classList.toggle('chosen',el.checked);
     section.querySelector('.mail-fields').hidden=!el.checked;
     section.querySelectorAll('[data-required]').forEach(field=>{field.required=el.checked});
   });
   showReasons();
   if(form.elements.reason)form.elements.explanation.required=form.elements.reason.value==='other';
   document.getElementById('mail-count').textContent=count
     ?'СК '+count+' · писем '+letters+(letters>100?' · максимум 100':'')
     :'Выберите СК';
   document.getElementById('chosen-total').textContent=count?'Выбрано '+count:'';
   document.getElementById('prepare').disabled=letters===0||letters>100;
   clear.disabled=count===0;
   const hint=form.querySelector('.file-warning');
   if(hint)hint.hidden=!fileInputs.some(el=>el.files.length);
   filter();
 };
 search?.addEventListener('input',filter);
 form.addEventListener('change',event=>{
   const field=event.target;
   if(field.type==='file'){
     const block=field.closest('.extras');
     const files=Array.from(field.files);
     block.querySelector('summary span').textContent=files.length?' · '+files.length:'';
     const list=block.querySelector('.file-list');
     list.replaceChildren();
     for(const file of files){
       const title=document.createElement('div');
       title.textContent=file.name;
       list.append(title);
     }
     if(files.length){
       const reset=document.createElement('button');
       reset.type='button';reset.className='text-action';reset.textContent='Убрать файлы';
       reset.onclick=()=>{field.value='';field.dispatchEvent(new Event('change',{bubbles:true}))};
       list.append(reset);
     }
   }
   update();
 });
 select.onclick=()=>{
   choices.forEach(el=>{if(el.dataset.ready==='1'&&!el.closest('section').hidden)el.checked=true});
   dirty=true;update();
 };
 clear.onclick=()=>{choices.forEach(el=>el.checked=false);dirty=true;update()};
 // Enter in the search, subject or address must never save shared text.
 form.addEventListener('keydown',event=>{
   if(event.key==='Enter'&&event.target.matches('input')&&event.target.type!=='file'&&!event.isComposing)event.preventDefault();
 });
 let dirty=false, leaving=false;
 const progress=document.getElementById('mail-progress'), step=document.getElementById('mail-step');
 const meter=document.getElementById('mail-meter'), warning=document.getElementById('mail-upload-error');
 const split=form.querySelector('.split'), prepare=document.getElementById('prepare');
 const saves=form.querySelectorAll('button[name=save]'), uploaded=new WeakMap();
 const fileInputs=Array.from(form.querySelectorAll('input[type=file]'));
 const restore=()=>{
   leaving=false;
   split.inert=false;
   saves.forEach(el=>el.disabled=false);
   progress.hidden=true;
   form.querySelectorAll('[data-mail-disabled]').forEach(el=>{el.disabled=false;delete el.dataset.mailDisabled});
   form.querySelectorAll('input[name=staged]').forEach(el=>el.remove());
   update();
 };
 const disable=el=>{if(!el.disabled){el.dataset.mailDisabled='1';el.disabled=true}};
 function upload(entry, index, count){
   const {file,key}=entry;
   if(uploaded.has(file))return Promise.resolve(uploaded.get(file));
   const data=new FormData();
   data.append('csrfmiddlewaretoken',form.elements.csrfmiddlewaretoken.value);
   data.append('context',form.elements.upload_context.value);
   data.append('variant',key);
   data.append('stamp',form.elements['stamp_'+key].value);
   data.append('file',file);
   return new Promise((resolve,reject)=>{
     const xhr=new XMLHttpRequest();
     const error='Загрузка прервалась. Проверьте соединение и повторите проверку.';
     xhr.open('POST',form.dataset.upload);
     xhr.responseType='json';
     xhr.timeout=120000;
     xhr.upload.onprogress=e=>{if(e.lengthComputable)meter.value=index+0.9*e.loaded/e.total};
     xhr.onerror=xhr.ontimeout=xhr.onabort=()=>reject(new Error(error));
     xhr.onload=()=>{
       if(xhr.status===200 && xhr.response?.upload_id){
         uploaded.set(file,xhr.response.upload_id);
         resolve(xhr.response.upload_id);
       }else{
         const fallback=xhr.status===403?'Проверьте свои права и обновите страницу.':
            xhr.status===413?'Файл превышает допустимый размер.':'Проверьте подключение и доступ к заявке.';
         reject(new Error(xhr.response?.error||fallback));
       }
     };
     step.textContent='Файл '+(index+1)+' из '+count+' · '+file.name;
     xhr.send(data);
   });
 }
 form.addEventListener('input',event=>{
   if(event.target!==search)dirty=true;
   if(event.target.matches('[data-original]'))showReasons();
 });
 form.addEventListener('submit',async event=>{
   if(leaving||!event.submitter){event.preventDefault();return}
   warning.hidden=true;
   leaving=true;
   if(event.submitter.name==='save'){
     if(fileInputs.some(el=>el.files.length)&&!window.confirm('После сохранения дополнительные файлы нужно будет приложить заново. Сохранить текст?')){
       leaving=false;
       event.preventDefault();
       return;
     }
     fileInputs.forEach(disable);
     // Do not submit all the unchanged company forms when saving a large batch.
     choices.filter(choice=>!choice.checked).forEach(choice=>{
       choice.closest('section').querySelectorAll('.mail-fields .variant').forEach(variant=>{
         const fields=Array.from(variant.querySelectorAll('input:not([type=hidden]),textarea'));
         if(fields.every(field=>field.value===(field.dataset.original||''))){
           variant.querySelectorAll('input,textarea').forEach(disable);
         }
       });
     });
     return;
   }
   event.preventDefault();
   split.inert=true;
   prepare.disabled=true;
   saves.forEach(el=>el.disabled=true);
   progress.hidden=false;
   try{
     const queue=[],staged={};
     choices.filter(el=>!el.checked).forEach(el=>{
       el.closest('section').querySelectorAll('.mail-fields input,.mail-fields textarea').forEach(disable);
     });
     for(const input of fileInputs){
       if(input.disabled)continue;
       const files=Array.from(input.files),key=input.name.slice(6);
       if(files.length>5)throw new Error('К одному письму можно добавить до пяти файлов.');
       if(files.reduce((n,f)=>n+f.size,0)>15*1024*1024)throw new Error('Вложения одного письма превышают 15 МБ.');
       for(const file of files)queue.push({file,key});
       disable(input);
     }
     if(queue.length){
       meter.max=queue.length;
       meter.value=0;
       for(let n=0;n<queue.length;n++){
         const entry=queue[n];
         const id=await upload(entry,n,queue.length);
         (staged[entry.key] ||= []).push(id);
         meter.value=n+1;
       }
       const receipts=document.createElement('input');
       receipts.type='hidden';receipts.name='staged';receipts.value=JSON.stringify(staged);
       form.append(receipts);
     }
     step.textContent='Проверяем адреса и готовим письма…';
     meter.removeAttribute('value');
     HTMLFormElement.prototype.submit.call(form);
   }catch(error){
     restore();
     warning.textContent=error.message;
     warning.hidden=false;
     warning.focus();
   }
 });
 window.addEventListener('pageshow',restore);
 window.addEventListener('beforeunload',event=>{
   if(dirty&&!leaving){event.preventDefault();event.returnValue=''}
 });
 update();
})();
