"use strict";
// Drop events own File objects only until the queue releases them. We bind the
// target profile (and world) before scheduling, never on the final IPC reply.
const LocalTransfer = (() => {
  let serial=0, leave, activeUpload;
  const command=op=>invoke("file_drop",{op});
  const text=s=>window.BlockHarborLanguage?.text(s)??s;
  // One drag can contain both valid and invalid files. A later warning
  // from an accepted file must not hide the rejection of its neighbours.
  function issue(reason,input=activeUpload){
    let message=text(String(reason?.message||reason||""));
    if(input?.batch){
      const {batch,file}=input;
      if(message){
        if(!batch.has(message))batch.set(message,new Set());
        batch.get(message).add(file.name);
      }
      message=Array.from(batch,([note,names])=>[...names].join(", ")+" — "+note).join("\n");
    }
    if(!message)return;
    $("#message").textContent=message;
    DownloadDock.warn(message,"import");
  }
  function context(){
    if(!model||interfaceLocked()||document.querySelector("dialog[open]"))return null;
    if(page==="builds") return {kind:"pack"};
    const id=active()?.id;
    if(!id||!toolsReady)return null;
    if(page==="mods" && !$("#modSyncView:not([hidden])"))return {kind:"mod",id};
    if(page==="maps")return {kind:"map",id};
    if(page==="worlds")return {kind:"data",id,world:$("#dataWorld").value};
    if(page==="visual")return {kind:Visual.selection,id};
    return null;
  }
  const supported={mod:["jar","zip"],pack:["zip","mrpack"],resource:["zip"],shader:["zip"],data:["zip"],map:["zip"]};
  function reset(){clearTimeout(leave);delete document.documentElement.dataset.fileOver;}
  function capture(e){
    if(!e.dataTransfer?.types.includes("Files") || e.target.closest?.("#syncDrop"))return;
    const info=context();
    if(!info||!supported[info.kind])return reset();
    e.preventDefault();
    e.stopImmediatePropagation();
    if(e.type==="dragover"){
      e.dataTransfer.dropEffect="copy";
      if(document.documentElement.dataset.fileOver!==info.kind)
        document.documentElement.dataset.fileOver=info.kind;
      clearTimeout(leave);
      leave=setTimeout(reset,500);
      return;
    }
    reset();
    if(info.kind==="data"){
      const reason=Worlds.dropProblem(info);
      if(reason)return issue(reason,null);
    }
    // A directory from Explorer can arrive as a zero-length File, even with
    // a .zip suffix. Inspect entries synchronously while the data store is open.
    const entries=[...e.dataTransfer.files];
    if(entries.length>64)return issue("Перетащи не больше 64 файлов за раз.",null);
    const items=Array.from(e.dataTransfer.items||[]).filter(i=>i.kind==="file");
    const allowed=supported[info.kind];
    const batch=entries.length>1 ? new Map() : null;
    const uploads=[];
    for(const [index,file] of entries.entries()){
      const entry=items[index]?.webkitGetAsEntry?.();
      const reason=entry?.isDirectory ? text("Перетащи файлы, а не папку.") :
        !file.size ? text("Файл пуст. Выбери другой файл.") :
        allowed.some(ext=>file.name.toLowerCase().endsWith("."+ext)) ? "" :
        text("Подходящие форматы")+" · "+allowed.map(x=>"."+x).join(", ");
      if(reason){
        if(!batch)return issue(reason,null);
        if(!batch.has(reason))batch.set(reason,new Set());
        batch.get(reason).add(file.name);
        continue;
      }
      uploads.push({...info,file,batch,serial:++serial});
    }
    if(!entries.length)return issue("Не удалось прочитать файл.",null);
    if(batch?.size)issue("",{batch});
    for(const input of uploads){
      if(info.kind==="pack") Packs.drop(input);
      else if(info.kind==="mod") Mods.drop(input);
      else if(info.kind==="map") Maps.drop(input);
      else if(info.kind==="data") Worlds.drop(input);
      else Visual.drop(input);
    }
  }
  document.addEventListener("dragover",capture,true);
  document.addEventListener("drop",capture,true);
  document.addEventListener("dragleave",e=>{if(!e.relatedTarget)reset();},true);
  document.addEventListener("dragend",reset,true);
  window.addEventListener("blur",reset);
  // Bound the IPC frame size. Never load a complete modpack in the WebView.
  function chunk(file){
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result.slice(reader.result.indexOf(",")+1));
      reader.onerror=reader.onabort=()=>reject(Error(text("Не удалось прочитать файл.")));
      reader.readAsDataURL(file);
    });
  }
  async function consume(input){
    const {file,kind,id,world}=input;
    const ticket=input.ticket=await command({action:"begin",name:file.name,size:file.size,kind,id,world});
    for(let offset=0;offset<file.size;){
      if(job?.cancelling)throw Error("Операция отменена");
      const part=file.slice(offset,offset+768*1024);
      const bytes=await chunk(part);
      const sent=await command({action:"append",ticket,offset,bytes});
      if(sent!==offset+part.size)throw Error("Не удалось прочитать файл.");
      offset=sent;
      if(job) renderProgress({stage:text("Загружаем файл"),done:offset,total:file.size});
    }
    if(job?.cancelling)throw Error("Операция отменена");
    return command({action:"consume",ticket});
  }
  async function run(input,action){
    // submitWork owns one writer at a time, even across foreground calls.
    activeUpload=input;
    try{return await action();}
    catch(error){issue(error);return null;}
    finally{
      if(input?.ticket)await command({action:"discard",ticket:input.ticket}).catch(issue);
      activeUpload=undefined;
    }
  }
  return {issue,consume,run};
})();
