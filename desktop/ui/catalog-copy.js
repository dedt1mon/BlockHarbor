"use strict";

// Only public search results have a native translation token. Installed
// summaries can reuse local answers, but never start IPC or persist text.
// Install observers and allocate translation tables only on the first
// catalogue binding. No startup language change should scan hidden shelves.
let catalogEngine;
const CatalogCopy = {
  installed(node,description) {
    return this.bind(node,{description},{installed:true});
  },
  bind(...args) { return (catalogEngine ??= createCatalogEngine()).bind(...args); },
  warm(...args) { return (catalogEngine ??= createCatalogEngine()).warm(...args); },
  version(...args) { return catalogEngine?.version(...args); }
};
function createCatalogEngine() {
  const languages = ["ru","en","de","es","fr","pt-BR","pl","zh-Hans","ja","ar"];
  const labels = {
    mod:["Мод","Mod","Mod","Mod","Mod","Mod","Mod","模组","MOD","تعديل"],
    modpack:["Сборка","Modpack","Modpack","Paquete de mods","Modpack","Pacote de mods","Paczka modów","整合包","MODパック","حزمة تعديلات"],
    shader:["Шейдеры","Shaders","Shader","Sombreadores","Shaders","Shaders","Shadery","光影","シェーダー","مؤثرات بصرية"],
    resourcepack:["Ресурс-пак","Resource pack","Ressourcenpaket","Paquete de recursos","Pack de ressources","Pacote de recursos","Paczka zasobów","资源包","リソースパック","حزمة موارد"],
    datapack:["Датапак","Data pack","Datenpaket","Paquete de datos","Pack de données","Pacote de dados","Paczka danych","数据包","データパック","حزمة بيانات"],
    map:["Карта","Map","Karte","Mapa","Carte","Mapa","Mapa","地图","マップ","خريطة"],
    release:["Версия","Version","Version","Versión","Version","Versão","Wersja","版本","バージョン","الإصدار"]
  };
  // Copies of public catalog captions, keyed by actual text, not by project.
  // A publisher edit immediately invalidates the entry, even for the same ID.
  const reviewed = new Map([
    ["the official modpack of the cobblemon mod, for fabric!",[
      "Официальная сборка мода Cobblemon для Fabric.","The official modpack of the Cobblemon mod, for Fabric!",
      "Das offizielle Modpack für die Mod Cobblemon auf Fabric.","El paquete oficial del mod Cobblemon para Fabric.",
      "Le modpack officiel du mod Cobblemon pour Fabric.","Pacote oficial do mod Cobblemon para Fabric.",
      "Oficjalna paczka moda Cobblemon dla Fabric.","适用于 Fabric 的 Cobblemon 官方整合包。","Fabric 向けの Cobblemon 公式 MOD パックです。","حزمة تعديلات Cobblemon الرسمية لمنصة Fabric."
    ]],
    ["beautiful graphics, speedy performance and familiar features in a simple package. deep freeze alpha!",[
      "Красивая графика, высокая производительность и знакомые функции в одной простой сборке. Альфа-версия Deep Freeze.",
      "Beautiful graphics, speedy performance and familiar features in a simple package. Deep Freeze alpha!",
      "Schöne Grafik, hohe Leistung und vertraute Funktionen in einem einfachen Paket. Deep Freeze Alpha!",
      "Buenos gráficos, gran rendimiento y funciones conocidas en un paquete sencillo. ¡Alfa de Deep Freeze!",
      "De beaux graphismes, de bonnes performances et des fonctions familières dans un pack simple. Version alpha de Deep Freeze.",
      "Belos gráficos, alto desempenho e funções conhecidas em um pacote simples. Versão alfa de Deep Freeze!",
      "Ładna grafika, wysoka wydajność i znane funkcje w prostej paczce. Wersja alfa Deep Freeze!",
      "简洁的整合包，包含精美画面、流畅性能和熟悉的功能。Deep Freeze 测试初版！",
      "美しいグラフィック、高いパフォーマンス、おなじみの機能をシンプルにまとめたパック。Deep Freeze アルファ版！",
      "رسومات جميلة وأداء سريع وميزات مألوفة في حزمة بسيطة. إصدار ألفا من Deep Freeze!"
    ]],
    ["fabric modpack with performance upgrades and familiar graphics options.",[
      "Сборка для Fabric с улучшенной производительностью и привычными настройками графики.",
      "Fabric modpack with performance upgrades and familiar graphics options.",
      "Fabric-Modpack mit optimierter Leistung und vertrauten Grafikeinstellungen.",
      "Paquete de mods para Fabric con mejoras de rendimiento y opciones gráficas conocidas.",
      "Modpack Fabric avec des performances améliorées et des réglages graphiques familiers.",
      "Pacote de mods para Fabric com melhorias de desempenho e opções gráficas conhecidas.",
      "Paczka modów do Fabric z lepszą wydajnością i znanymi ustawieniami grafiki.",
      "包含性能优化和熟悉的图形设置的 Fabric 整合包。","性能向上とおなじみのグラフィック設定をまとめた Fabric MOD パック。","حزمة تعديلات Fabric مع تحسينات للأداء وخيارات رسوم مألوفة."
    ]],
    ["僵尸入侵 100 天（高版本惊变重制）—— same as forge labs 100 days zombie apocalypse in new minecraft",[
      "100 дней нашествия зомби. Ремейк сценария зомби-апокалипсиса Forge Labs для новых версий Minecraft.",
      "100 days of zombie invasion. A remake of the Forge Labs zombie apocalypse scenario for newer Minecraft versions.",
      "100 Tage Zombie-Invasion. Eine Neuauflage der Zombie-Apokalypse von Forge Labs für neuere Minecraft-Versionen.",
      "100 días de invasión zombi. Una recreación del apocalipsis zombi de Forge Labs para versiones recientes de Minecraft.",
      "100 jours d’invasion zombie. Une adaptation de l’apocalypse zombie de Forge Labs pour les versions récentes de Minecraft.",
      "100 dias de invasão zumbi. Uma recriação do apocalipse zumbi de Forge Labs para versões recentes do Minecraft.",
      "100 dni inwazji zombie. Odnowiona wersja apokalipsy zombie od Forge Labs do nowszych wersji Minecrafta.",
      "僵尸入侵 100 天（高版本惊变重制）。在新版 Minecraft 中重现 Forge Labs 的百日僵尸末日挑战。",
      "ゾンビ襲来の100日間。Forge Labs のゾンビ黙示録を新しいバージョンの Minecraft で再現。",
      "مئة يوم من غزو الزومبي. إعادة تقديم سيناريو نهاية العالم بالزومبي من Forge Labs في إصدارات Minecraft الأحدث."
    ]]
  ]);
  // Frequent public first-page captions, available even if the translation
  // service reaches its limit. An author edit can't inherit the old answer.
  const ruCaptions=new Map([
    ["displays a map of the nearby world terrain, players, mobs, entities in the corner of your screen. lets you create waypoints which help you find the locations you've marked.", "Показывает в углу экрана карту местности, игроков, мобов и другие объекты. Путевые точки помогают вернуться к отмеченным местам."],
    ["adds a full screen world map which shows you what you have explored in the world. works great together with xaero's minimap.", "Полноэкранная карта исследованных территорий. Хорошо сочетается с мини-картой Xaero."],
    ["a high-performance rendering engine replacement for minecraft, which greatly improves frame rates and reduces micro-stutter.", "Высокопроизводительная замена движка отрисовки Minecraft, которая заметно повышает частоту кадров и уменьшает микрозадержки."],
    ["a modern shader pack loader for minecraft intended to be compatible with existing optifine shader packs", "Современный загрузчик шейдеров для Minecraft, рассчитанный на совместимость с существующими шейдерами OptiFine."],
    ["preserving the elements of minecraft with exceptional quality, detail, and performance.", "Сохраняет облик Minecraft с высоким качеством изображения, детализацией и производительностью."],
    ["transforming the visuals of minecraft with exceptional quality, detail, and performance.", "Преображает графику Minecraft с высоким качеством изображения, детализацией и производительностью."],
    ["shaderpack for minecraft: java edition. it's bright, colorful, and distinct.", "Яркие и красочные шейдеры с узнаваемым стилем для Minecraft: Java Edition."],
    ["🌙 the dark mode resource pack for minecraft: java edition", "🌙 Ресурс-пак с тёмной темой для Minecraft: Java Edition."],
    ["dramatic skys is an add on pack that will make the skies in your game hd with realistic clouds and lighting. this pack works with any other resource pack, just simply add it over any other pack on the selection screen!", "Dramatic Skys добавляет небо высокого разрешения с реалистичными облаками и освещением. Совместим с любыми ресурс-паками, если поставить его выше них в списке."],
    ["hostile mobs dig out of the ground or poof into existence when they spawn!", "При появлении враждебные мобы выкапываются из земли или возникают в клубах дыма."],
    ["supported entities and items such as torches, lanterns, or enchanted gear emit light! server-side!", "Поддерживаемые сущности и предметы, включая факелы, фонари и зачарованное снаряжение, излучают свет. Работает на сервере."],
    ["a client-side optimization modpack with a few extra tweaks.", "Клиентская сборка для оптимизации с несколькими дополнительными улучшениями."],
  ]);
  const reviewedFor=(raw,lang)=>reviewed.get(raw.toLowerCase().replace(/\s+/g," "))?.[languages.indexOf(lang)]
    || (lang==="ru" && ruCaptions.get(raw.toLowerCase()));
  const language = () => languages.includes(document.documentElement.lang) ? document.documentElement.lang : "ru";
  const code = lang => lang === "zh-Hans" ? "zh-CN" : lang;
  const bindings = new WeakMap(), visible = new WeakSet(), pending = new Map(), queue = new Set();
  const recent = new Map(), failed = new Map();
  const storageKey = "bh4:catalog:translations:2";
  const valid = text => typeof text==="string" && text.length>0 && text.length<=1500 && !/[<>\x00-\x1f]/.test(text);
  let hydrated=false, flush=0, active=0;
  function readCache() {
    if (hydrated) return;
    hydrated=true;
    try {
      const items=JSON.parse(localStorage.getItem(storageKey) || "[]");
      if (Array.isArray(items)) for (const pair of items.slice(-384)) {
        if (Array.isArray(pair) && typeof pair[0]==="string" && pair[0].length<=1000 && valid(pair[1])) {
          // D2 could persist an unchanged source as a successful answer.
          let source;
          try { source=JSON.parse(pair[0]); } catch { continue; }
          if (Array.isArray(source) && languages.includes(source[0]) && typeof source[1]==="string"
              && source[1].trim()!==pair[1].trim()) recent.set(pair[0],pair[1]);
        }
      }
    } catch { /* in-memory only */ }
  }
  function persist() {
    if (!flush) return;
    clearTimeout(flush);
    flush=0;
    try { localStorage.setItem(storageKey,JSON.stringify([...recent])); } catch {}
  }
  window.addEventListener("pagehide",persist);
  function remember(key,text) {
    recent.set(key,text);
    if (recent.size>384) recent.delete(recent.keys().next().value);
    clearTimeout(flush);
    flush=setTimeout(persist,400);
  }

  // A browser with installed detection/translation models can work offline.
  // Never prompt the player for model downloads or require a user API key.
  const latin = {
    de:/\b(der|für|und|eine?|die|mit|das|auf)\b/i, es:/\b(para el|una|del|los|las|que|con|un paquete)\b/i,
    fr:/\b(les|pour|avec|des|est|dans|une|vous)\b/i, "pt-BR":/\b(para o|um|uma|com|dos|seu|você)\b/i,
    pl:/\b(jest|dla|oraz|się|który|poprawia)\b/i, it:/\b(gli|della|per il|delle|il)\b/i
  };
  function guess(raw) {
    if (/[ぁ-ヿ]/u.test(raw)) return "ja";
    if (/\p{Script=Han}/u.test(raw)) return "zh-CN";
    if (/\p{Script=Hangul}/u.test(raw)) return "ko";
    if (/\p{Script=Arabic}/u.test(raw)) return "ar";
    if (/[іїєґ]/iu.test(raw)) return "uk";
    if (/\p{Script=Cyrillic}/u.test(raw)) return "ru";
    return Object.keys(latin).find(key=>latin[key].test(raw)) || "en";
  }
  // Share construction as well as results. Only installed models are used.
  // A lease prevents disposing a translator while its final card is pending.
  const models=new Map(), sources=new Map(), coverage=new WeakMap();
  async function using(api,options,key,run) {
    if (!api) return;
    let slot=models.get(key);
    if (!slot) {
      const ready=Promise.resolve().then(async()=>{
        if (await api.availability(options)!=="available") return;
        return api.create(options);
      }).catch(()=>null);
      slot={ready,users:0};
      models.set(key,slot);
    }
    clearTimeout(slot.expire);
    slot.users++;
    try {
      const model=await slot.ready;
      if (model) return await run(model);
    } finally {
      if (!--slot.users) slot.expire=setTimeout(()=>{
        if (slot.users || models.get(key)!==slot) return;
        models.delete(key);
        slot.ready.then(model=>model?.destroy?.()).catch(()=>{});
      },30000);
    }
  }
  async function detect(raw) {
    if (sources.has(raw)) return sources.get(raw);
    let source=guess(raw);
    try {
      const result=await using(window.LanguageDetector,undefined,"detect",async d=>(await d.detect(raw))[0]);
      const tag=result?.detectedLanguage?.split("-")[0];
      if (tag && result.confidence>=.8) source=tag==="zh"?"zh-CN":tag==="pt"?"pt-BR":tag;
    } catch {}
    sources.set(raw,source);
    if (sources.size>384) sources.delete(sources.keys().next().value);
    return source;
  }
  // Native service permits at most two simultaneous requests. Do not
  // consume its budget for a page/language left while detection was running.
  const waiting=[];
  let remoteActive=0, backgroundActive=0, remoteWarm=0;
  // Keep a native translation lane for the visible page. Cap speculative
  // use of the shared 5000-character daily allowance even across long walks.
  let remaining=1400;
  function sendNext() {
    while (remoteActive<2 && waiting.length) {
      const visibleJob=waiting.findIndex(({state})=>{
        const owner=pending.get(state.key);
        return owner && [...owner.cards].some(s=>s.node && current(s) && s.token);
      });
      if (visibleJob<0 && remoteWarm) return;
      const {state,source,target,resolve,task}=waiting.splice(Math.max(0,visibleJob),1)[0];
      const owner=pending.get(state.key);
      const live=owner && [...owner.cards].find(s=>s.token && current(s) && (visibleJob<0 || s.node));
      if (task!==owner || !live || (!live.node && (live.rank>=6 || live.raw.length>remaining))) { resolve(null); continue; }
      if (!live.node) { remaining-=live.raw.length;remoteWarm++; }
      remoteActive++;
      Promise.resolve().then(()=>invoke("packs",{op:{action:"translate",source,target,token:live.token}}))
        .then(resolve,()=>resolve(null)).finally(()=>{
          remoteActive--;
          if (!live.node) remoteWarm--;
          sendNext();
        });
    }
  }
  // Time spent waiting behind another card is not inference time. The
  // native worker owns its own deadline, starting when it actually runs.
  async function local(state,task) {
    const {raw,lang}=state;
    const source=await detect(raw);
    if (pending.get(state.key)!==task || task.expired) return;
    if (![...pending.get(state.key)?.cards || []].some(current)) return;
    const target=code(lang);
    if (source===target) return sameLanguage;
    const options={sourceLanguage:source,targetLanguage:target};
    try {
      const output=await using(window.Translator,options,source+":"+target,model=>model.translate(raw));
      if (valid(output) && output.trim()!==raw) return output;
    } catch {}
    const requests=pending.get(state.key)?.cards;
    if (pending.get(state.key)!==task || task.expired) return;
    if (state.token || requests && [...requests].some(s=>s.token && current(s))) return new Promise(resolve=>{
      clearTimeout(task.timeout);
      waiting.push({state,source,target,resolve,task});
      sendNext();
    });
  }

  function current(state) {
    if (!state.node) return state.lang===language() && state.wanted();
    return state.node.isConnected && state.lang===language() && bindings.get(state.node)===state
      && visible.has(state.node);
  }
  function paint(state,text) {
    if (!state.node || bindings.get(state.node)!==state || state.lang!==language()) return;
    const {node,facts}=state;
    const caption=text && text.length<100 && facts ? text+"\n"+facts : text || facts || "";
    if (node.textContent!==caption) node.textContent=caption;
    node.hidden=!caption;
    if (state.scope.installed && node.hasAttribute("title")) node.title=caption;
  }
  const sameLanguage=Symbol();
  let scheduled=false;
  function drain() {
    scheduled=false;
    // Visible primary cards first, partially visible rows next. A rebind or
    // duplicate card attaches to the in-flight result even when all lanes run.
    const priority=state=>state.node ? (coverage.get(state.node)||0) : -1-state.rank;
    for (const state of [...queue].sort((a,b)=>priority(b)-priority(a))) {
      queue.delete(state);
      if (!current(state)) continue;
      const {key}=state;
      if (recent.has(key)) { paint(state,recent.get(key)); continue; }
      const prior=pending.get(key);
      if (prior) { prior.cards.add(state); continue; }
      if ((failed.get(key)||0)>Date.now()) continue;
      if (active>=4 || (!state.node && backgroundActive>=2)) {queue.add(state);continue;}
      if (!state.node) backgroundActive++;

      const task={cards:new Set([state])};
      active++;
      pending.set(key,task);
      Promise.race([local(state,task),new Promise(resolve=>{task.timeout=setTimeout(()=>{task.expired=true;resolve(null);},9000);})])
        .catch(()=>null).then(value=>{
          if (value===sameLanguage) return;
          if (valid(value) && value.trim()!==state.raw) {
            remember(key,value);
            for (const card of task.cards) if (current(card)) paint(card,value);
          } else if ([...task.cards].some(s=>s.node && s.token && current(s))) {
            // A transient failure must be recoverable on re-entry. Don't
            // mutate the source text or refresh an idle page in a loop.
            failed.set(key,Date.now()+3500);
            if (failed.size>256) failed.delete(failed.keys().next().value);
          }
        }).finally(()=>{
          clearTimeout(task.timeout);
          pending.delete(key);
          active--;
          if (!state.node) backgroundActive--;
          drain();
        });
    }
  }
  // Warm text only, never fabricate DOM cards or detach a visible observer.
  // Metadata (release, loader, game) is recomputed by bind for each context.
  // Only the exact public caption and target language can share translations.
  function warm(hits,scope,wanted=()=>true,localOnly=false) {
    if (!hits?.length || !wanted()) return;
    const lang=language();
    readCache();
    for (const state of queue) if (!state.node && !current(state)) queue.delete(state);
    for (const [rank,hit] of hits.slice(0,24).entries()) {
      const raw=(hit.description || hit.summary || "").trim();
      if (!raw || reviewedFor(raw,lang)) continue;
      const key=JSON.stringify([lang,raw]);
      if (recent.has(key) || (failed.get(key)||0)>Date.now()) continue;
      // Neighbour inventories may use on-device translation without
      // spending the shared remote allowance on unseen catalogues.
      const state={node:null,lang,key,raw,token:localOnly ? null : hit.translationToken,rank,wanted};
      const prior=pending.get(key);
      if (prior) prior.cards.add(state);
      else if (queue.size<140) queue.add(state);
    }
    if (!scheduled) { scheduled=true;queueMicrotask(drain); }
  }
  function schedule(node) {
    const state=bindings.get(node);
    if (!state || !state.raw || state.reviewed) return;
    if (recent.has(state.key)) { paint(state,recent.get(state.key)); return; }
    if (state.scope.installed) return;
    if (!visible.has(node)) return;
    const task=pending.get(state.key);
    if (task) { task.cards.add(state);return; }
    queue.add(state);
    if (!scheduled) { scheduled=true;queueMicrotask(drain); }
  }
  const observer = new IntersectionObserver(entries=>{
    for (const entry of entries) {
      coverage.set(entry.target,entry.intersectionRatio);
      if (entry.isIntersecting) {
        visible.add(entry.target);
        const state=bindings.get(entry.target);
        if (state && (state.scope.installed || state.lang!==language()))
          bind(entry.target,state.hit,state.scope);
        else schedule(entry.target);
      } else {
        visible.delete(entry.target);
        queue.delete(bindings.get(entry.target));
      }
    }
  },{threshold:[0,.5,1]});
  const engineLabels={fabric:"Fabric",forge:"Forge",neoforge:"NeoForge",quilt:"Quilt",vanilla:"Vanilla"};
  function bind(node,hit,scope) {
    readCache();
    const old=bindings.get(node);
    if (old) { queue.delete(old); pending.get(old.key)?.cards.delete(old); }
    const lang=language(), index=languages.indexOf(lang);
    const raw=(hit.description || hit.summary || "").trim();
    const key=JSON.stringify([lang,raw]);
    const reviewedText=reviewedFor(raw,lang);
    const details=[];
    // Only modpack cards use the additional compatibility summary.
    // Never strip any part of the author's own (possibly translated) text.
    if (scope.kind==="modpack") {
      if (scope.release) details.push(labels.release[index]+" "+scope.release);
      if (scope.game) details.push("Minecraft "+scope.game);
      if (Object.hasOwn(engineLabels,scope.loader)) details.push(engineLabels[scope.loader]);
      if (!details.length && !hit.githubOnly) details.push("Modrinth");
      if (!scope.release) details.unshift(labels.modpack?.[index]);
    }
    const facts=details.filter(Boolean).join(" · ");
    const state={node,raw,lang,key,token:hit.translationToken,facts,hit,scope,reviewed:!!reviewedText};
    bindings.set(node,state);
    node.dataset.catalogDescription="";
    node.translate=false;
    node.dir="auto";
    paint(state,recent.get(key) || reviewedText || raw);
    if (!old) observer.observe(node);
    schedule(node);
  }
  new MutationObserver(()=>{
    for (const node of document.querySelectorAll("[data-catalog-description]")) {
      const state=bindings.get(node);
      if (state && state.lang!==language()) bind(node,state.hit,state.scope);
    }
  }).observe(document.documentElement,{attributes:true,attributeFilter:["lang"]});
  // Reuse already-fetched release metadata. Never fetch versions just to
  // fill space, and don't imply a game/loader pair across separate releases.
  function version(node,hit,release) {
    const state=bindings.get(node);
    if (state?.hit!==hit || state.scope.kind!=="modpack") return;
    const filters=state.scope.filters || state.scope;
    if (!release?.number || !Array.isArray(release.games) || !Array.isArray(release.loaders)) {
      if (state.scope.filters) bind(node,hit,filters);
      return;
    }
    const game=filters.game || (release.games.length===1 ? release.games[0] : "");
    const loader=filters.loader || (release.loaders.length===1 ? release.loaders[0] : "");
    if ((game && !release.games.includes(game)) || (loader && !release.loaders.includes(loader))) return;
    bind(node,hit,{kind:"modpack",filters,game,loader,release:release.number});
  }
  return {bind,version,warm};
}
