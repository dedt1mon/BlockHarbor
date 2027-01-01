"use strict";

const Diagnostics = (() => {
  const request = (id,action,fields={}) => invoke("diagnostics",{id,op:{action,...fields}});
  const stages = {game:"Игра",install:"Установка",launch:"Запуск"};
  let current, records=[], generation=0, writing=false;
  function el(tag,text,cls) {
    const node=document.createElement(tag);
    if (text) node.textContent=text;
    if (cls) node.className=cls;
    return node;
  }
  function controls() {
    $("#buildErrorsPanel").classList.toggle("panel",!!records.length);
    $("#buildErrorsPanel .build-errors-heading").hidden =
      $("#diagClear").hidden = $("#diagExport").hidden = !records.length;
    $("#diagExport").disabled=$("#diagClear").disabled=writing || interfaceLocked() || !records.length;
  }
  function date(ms) {
    return new Date(ms).toLocaleString(document.documentElement.lang || "ru",{dateStyle:"medium",timeStyle:"short"});
  }
  function groupCard(events) {
    const {finding:f,item:last}=events[0];
    const panel=el("article",null,"diagnostic-finding"), line=el("div",null,"line");
    line.append(el("h3",f.title),el("small",date(last.created)));
    const details=el("details"), rows=el("ul",null,"build-error-events");
    for(const {item,finding} of events) {
      const row=el("li");
      const note=[loaders[item.loader]||item.loader,item.game,
        item.exitCode!=null?"Код завершения "+item.exitCode:""].filter(Boolean).join(" · ");
      row.append(el("strong",stages[item.stage]||item.stage),el("small",date(item.created)),
        el("pre",[note,finding.message,...(finding.files||[])].filter(Boolean).join("\n")));
      rows.append(row);
    }
    details.append(el("summary","Подробности ("+events.length+")"),rows);
    panel.append(line,el("p",f.advice),details);
    return panel;
  }
  async function load(id) {
    const ticket=++generation;
    current=id; records=[]; controls();
    const list=$("#diagRecords");
    list.replaceChildren();
    try {
      const items=await readInventory(request(id,"history"),()=>{
        if (ticket===generation && current===id) list.textContent="Загружаем записи…";
      });
      if(ticket!==generation || current!==id) return;
      // A cached 4.0.8 history can mix missing catalog tags with real
      // errors. Never clear a record the player did not actually see.
      const visible=items.map(item=>({...item,findings:item.findings.filter(f=>
        f.severity==="error" || !["catalog_game","catalog_loader"].includes(f.id))
      })).filter(item=>item.findings.length);
      const groups=new Map();
      for(const item of visible) for(const finding of item.findings) {
        const key=JSON.stringify([finding.id,finding.title,finding.advice]);
        if(!groups.has(key)) groups.set(key,[]);
        groups.get(key).push({item,finding});
      }
      records=visible;
      window.Classic?.inventoryCount(id,"diagnostics",groups.size);
      list.replaceChildren(...Array.from(groups.values(),groupCard));
      if(!groups.size) list.append(el("p","Пока нет записанных ошибок.","empty"));
    } catch (e) {
      if(ticket===generation) list.textContent=e?.message||String(e);
    } finally {controls();}
  }
  let connected=false;
  function sync() {
    if (!connected) {
      if (page!=="diagnostics") return;
      ensurePanel("diagnostics");
      $("#diagExport").onclick=()=>act(false);
      $("#diagClear").onclick=()=>act(true);
      connected=true;
    }
    const id=page==="diagnostics"?active()?.id:null;
    if(!id || interfaceLocked()) {
      if(current) ++generation;
      current=null;records=[];
      if(id) $("#diagRecords").textContent="Дождись завершения текущей операции.";
      controls();return;
    }
    if(id!==current) load(id);
    else controls();
  }
  async function act(clear) {
    if(!current || interfaceLocked() || writing || !records.length) return;
    const id=current,ticket=generation;
    const arrival=clear?null:window.DownloadArrivalUI?.capture($("#diagExport"));
    writing=true;controls();
    try {
      if(clear) {
        await request(id,"clear",{keys:records.map(r=>r.id)});
        if(ticket===generation) await load(id);
        notify("История ошибок очищена");
      } else {
        const result=await request(id,"download");
        if(result?.name) {
          window.DownloadArrivalUI?.complete(arrival);
          notify("Отчёт об ошибках сохранён в папке «Загрузки» · "+result.name);
        }
      }
    } catch(e) {report(e);}
    finally {writing=false;controls();}
  }

  async function check(p, source = active) {
    const result = await foreground("diagnostics", p.id, "Проверяем моды", async () => {
      const decision = await request(p.id, "preflight");
      // A late response to a cancelled check must never resume the launch.
      return job?.cancelling ? null : decision;
    });
    if (!result || busy() || p.id !== source()?.id) return null;
    if (result.approval === null && Array.isArray(result.findings)) return result;
    if (typeof result.approval !== "string" || !result.approval || !result.findings?.length) {
      report("Не удалось проверить моды. Повтори запуск.");
      return null;
    }
    // The core verifies this token against the files again, records
    // conflicts in build history and continues without a second prompt.
    return result;
  }

  function openHistory() {
    if ($("#inbox").open) $("#inbox").close();
    current=null;
    show("diagnostics");
  }
  function connect() {
    $("#goToDiagnostics").onclick=openHistory;
  }
  return {connect,sync,check,openHistory};
})();
