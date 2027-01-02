"""Verify the offline client methods for the pre-PlayerSkinWidget renderer.
Pass an existing folder of official <version>.jar files. Never distribute them.
"""
from pathlib import Path
import sys
import zipfile
from check_skin_api import members, public, object_type, check
from test_outfit_model import table

def verify(archive,v):
    check(archive,v)
    _,game,instance,_,screen,base,_,width,kids,add,listener,remove,btn,click,text,literal,txtclass,builder,bounds,build=table('screen',v)
    _,title,pause,_,widget,view,upload,overlay,height,active,x,y,w,h,access,_=table('wardrobe',v)
    manager,dynamic,raw,put,reg,release=table('skins',v)[7:]
    game_api=members(archive,game)
    tm=members(archive,object_type(public(game_api,manager,'()')))
    assert public(game_api,screen,'')=='L'+base+';'
    assert public(game_api,overlay,'()').startswith('L')
    image=members(archive,raw)
    assert public(image,'<init>','(IIZ)')=='V'
    assert public(image,put,'(III)')=='V'
    assert public(members(archive,dynamic),upload,'()')=='V'
    idt=public(tm,reg,'(Ljava/lang/String;L'+dynamic+';)')
    assert public(tm,release,'('+idt+')')=='V'
    assert public(members(archive,view),'<init>','(IIIIIII'+idt+'IIL'+click+';)')=='V'
    for menu in [title,pause]:
        assert members(archive,menu)['parent']==base
    b=members(archive,base)
    assert public(b,width,'')==public(b,height,'')=='I'
    assert public(b,kids,'()')=='Ljava/util/List;'
    assert b[add,'(L'+listener+';)']=='L'+listener+';'
    if v.startswith(('1.14','1.15','1.16')):assert b[remove,'']=='Ljava/util/List;'
    else:assert b[remove,'(L'+listener+';)']=='V'
    ui=members(archive,widget)
    assert public(ui,active,'')=='Z'
    assert public(ui,x,'' if access=='field' else '()')==public(ui,y,'' if access=='field' else '()')=='I'
    assert public(ui,w,'()')=='I'
    if h!='-':assert public(ui,h,'()')=='I'
    button=members(archive,btn)
    if builder=='-':
        label='Ljava/lang/String;' if v.startswith(('1.14','1.15')) else 'L'+text+';'
        assert public(button,'<init>','(IIII'+label+'L'+click+';)')=='V'
    else:
        handle=object_type(public(button,builder,'(L'+text+';L'+click+';)'))
        assert public(members(archive,handle),bounds,'(IIII)')=='L'+handle+';'
        assert public(members(archive,handle),build,'()')=='L'+btn+';'
    print('PASS',v,'official menu, button, skin and texture descriptors',flush=True)

if __name__=='__main__':
    for p in sorted(Path(sys.argv[1]).glob('1.*.jar')):
        if table('wardrobe',p.stem)[3]=='-':
            with zipfile.ZipFile(p) as z: verify(z,p.stem)
