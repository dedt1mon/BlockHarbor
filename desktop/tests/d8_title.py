"""The UI uses the actual createdId, not the current build or the raw title."""
from ui import setup,expect,sync_playwright,open_create,snapshot
import os
TEST="""async()=>{
  Object.assign(mock.state,{profiles:[{id:"first",name:"Остров",loader:"fabric",version:"1.20.1"}],active:"first",starterEnabled:true});
  await update();
  const api=window.__TAURI_INTERNALS__,send=api.invoke;
  window.optimized=[];
  api.invoke=async (cmd,args)=>{
    if(cmd==="mods" && args.op.action==="optimize"){optimized.push(args.id);return {changed:false};}
    if(cmd!=="apply" || args.op.action!=="create")return send(cmd,args);
    const {name,version,loader}=args.op;
    if(name!=="Остров" || !args.op.optimize)throw Error("Invalid create");
    // Simulate two new profiles visible at commit and original still active.
    mock.state.profiles.push({id:"parallel",name:"Остров (1)",loader,version},
      {id:"new",name:"Остров (2)",loader,version});
    return {...mock.state,createdId:"new"};
  };
}"""
with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
    p,errors=setup(browser,classic=True)
    q=p.locator
    expect(q("#classicWelcome")).to_be_visible()
    p.evaluate(TEST)
    open_create(p)
    q("#name").fill("Остров")
    q("#game").select_option("1.20.1")
    q("#loader").select_option("fabric")
    expect(q("#save")).to_be_enabled()
    p.evaluate("document.getElementById('starterToggle').checked=true")
    q("#save").click()
    expect(q("#editor")).to_be_hidden()
    p.wait_for_function("()=>optimized.length>0",timeout=7000)
    assert p.evaluate("optimized")==["new"]
    assert p.evaluate("model.profiles.map(p=>[p.id,p.name])")==[["first","Остров"],["parallel","Остров (1)"],["new","Остров (2)"]]
    expect(q("#library")).to_contain_text("Остров (2)")
    assert not errors,errors
    snapshot(p,"d8-titles")
    print("PASS createdId targets only the new build, two same-name arrivals, original active and unchanged")
