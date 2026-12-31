"""Check only class/member descriptors, without loading or executing the game.

Usage: python check_skin_api.py <directory containing official VERSION.jar files>
Never copy client binaries or mappings into the launcher.
"""
from pathlib import Path
import io
import struct
import sys
import zipfile
from test_skin_profiles import BINDINGS


def members(jar, name):
    f = io.BytesIO(jar.read(name+'.class'))
    assert f.read(4) == bytes.fromhex('cafebabe')
    f.read(4)

    def u2():
        return struct.unpack('>H', f.read(2))[0]

    count = u2()
    cp = {}
    i = 1
    while i < count:
        tag = f.read(1)[0]
        if tag == 1:
            cp[i] = f.read(u2()).decode(errors='replace')
        elif tag == 7:
            cp[i] = u2()
        else:
            f.seek({3:4,4:4,5:8,6:8,8:2,9:4,10:4,11:4,12:4,15:3,16:2,17:4,18:4,19:2,20:2}[tag],1)
            if tag in (5,6):
                i += 1
        i += 1
    u2()
    assert cp[cp[u2()]] == name
    parent = cp[cp[u2()]]
    f.seek(u2()*2, 1)
    names = {}
    for _ in range(2):
        for _ in range(u2()):
            flags, key, descriptor = u2(), cp[u2()], cp[u2()]
            args, _, result = descriptor.rpartition(')')
            signature = key, args + ')' if args else ''
            names[signature] = result
            names['public', signature] = bool(flags & 1)
            for _ in range(u2()):
                u2()
                f.seek(struct.unpack('>I',f.read(4))[0],1)
    names['parent'] = parent
    return names


def object_type(t):
    assert t.startswith('L') and t.endswith(';')
    return t[1:-1]


def public(symbols, name, args):
    assert symbols['public',(name,args)], (name, args)
    return symbols[name,args]


def check(jar, v):
    old = {
        '1.8':('bsu','z','t','N','ctp','b'),
        '1.8.9':('ave','A','u','P','blz','b'),
        '1.12.2':('bib','z','v','N','cdg','c')
    }
    if v.startswith('26.'):
        g='net/minecraft/client/Minecraft'
        get,conn,by_name,manager='getInstance','getConnection','getPlayerInfo','getTextureManager'
    elif v in old:
        g,get,conn,manager,dynamic,entries = old[v]
        by_name,register,release='a','a','c'
        skin,model=('a','f') if v=='1.12.2' else ('e','g')
    elif len(BINDINGS[v])==18:
        g,get,conn,by_name,lookup,skin_get,manager,dynamic,image,pixel,register,release,base,ident,factory,fmt,label,asset=BINDINGS[v]
    else:
        g,get,conn,by_name,skin,model,manager,dynamic,image,pixel,register,release = BINDINGS[v]
    game=members(jar,g)
    assert game[get,'()']=='L'+g+';'
    net=members(jar,object_type(game[conn,'()']))
    row=net[by_name,'(Ljava/lang/String;)']
    info=members(jar,object_type(row))
    tm=members(jar,object_type(game[manager,'()']))
    if v.startswith('26.'):
        assert info['skinLookup','']=='Ljava/util/function/Supplier;'
        body=members(jar,object_type(info['getSkin','()']))
        texture=body['body','()']
        assert body['cape','()']==body['elytra','()']==texture
        assert body['insecure','('+texture*3+body['model','()']+')']==info['getSkin','()']
        asset='net/minecraft/core/ClientAsset$ResourceTexture'
        key='Lnet/minecraft/resources/Identifier;'
        assert members(jar,asset)['<init>','('+key+key+')']=='V'
        prefix='net/minecraft/client/renderer/texture/'
        native='com/mojang/blaze3d/platform/NativeImage'
        assert members(jar,native)['setPixel','(III)']=='V'
        assert tm['release','('+key+')']=='V'
        args='(Ljava/util/function/Supplier;L'+native+';)'
        if prefix+'ExternalTextureProvider.class' in jar.namelist():
            r=members(jar,prefix+'TextureResources')
            assert r['from2dImage',args]=='L'+prefix+'TextureResources;'
            assert tm['registerProvider','('+key+'L'+prefix+'TextureProvider;)']=='V'
            return 'provider'
        assert members(jar,prefix+'DynamicTexture')['<init>',args]=='V'
        assert tm['register','('+key+'L'+prefix+'AbstractTexture;)']=='V'
        return 'dynamic'
    if v not in old and len(BINDINGS[v])==18:
        assert info[lookup,'']=='Ljava/util/function/Supplier;'
        skin=members(jar,object_type(info[skin_get,'()']))
        key='L'+ident+';'
        assert public(members(jar,ident),'<init>' if factory=='-' else factory,'(Ljava/lang/String;Ljava/lang/String;)')==('V' if factory=='-' else key)
        model=skin['e' if asset=='-' else 'd','()']
        model_type=members(jar,object_type(model))
        assert model_type['a','']==model_type['b','']==model
        if asset=='-':
            assert public(skin,'<init>','('+key+'Ljava/lang/String;'+key*2+model+'Z)')=='V'
            assert skin['c','()']==skin['d','()']==key
        else:
            body=skin['a','()']
            assert skin['b','()']==skin['c','()']==body
            assert public(skin,'a','('+body*3+model+')')==info[skin_get,'()']
            assert public(members(jar,asset),'<init>','('+key*2+')')=='V'
        assert members(jar,image)[pixel,'(III)']=='V'
        assert members(jar,image)['<init>','(IIZ)']=='V'
        args='(' + ('Ljava/util/function/Supplier;' if label=='label' else '')+'L'+image+';)'
        assert public(members(jar,dynamic),'<init>',args)=='V'
        assert public(tm,register,'('+key+'L'+base+';)')=='V'
        assert public(tm,release,'('+key+')')=='V'
        return ('skin record' if asset=='-' else 'resource record')+' '+fmt+' '+label
    location=tm[register,'(Ljava/lang/String;L'+dynamic+';)']
    assert tm[release,'('+location+')']=='V'
    assert info[model,'']=='Ljava/lang/String;'
    assert info[skin,'']==(location if v in ('1.8','1.8.9') else 'Ljava/util/Map;')
    if v in old:
        entity=members(jar,object_type(game['h','']))
        assert members(jar,entity['parent'])['b','()']==row
        assert info['a','()']=='Lcom/mojang/authlib/GameProfile;'
        assert tm[entries,'']=='Ljava/util/Map;'
        assert members(jar,dynamic)['<init>','(Ljava/awt/image/BufferedImage;)']=='V'
        return 'entity and list'
    assert members(jar,image)[pixel,'(III)']=='V'
    assert members(jar,image)['<init>','(IIZ)']=='V'
    assert members(jar,dynamic)['<init>','(L'+image+';)']=='V'
    return 'per-player map'


if __name__=='__main__':
    for p in sorted(Path(sys.argv[1]).glob('*.jar')):
        with zipfile.ZipFile(p) as jar:
            print('PASS',p.stem,check(jar,p.stem))
