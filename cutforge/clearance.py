"""Local declarations and blocking rules. The engine cannot authenticate a license."""
from datetime import date
from . import story,trust
from .story import keys,require
OP='film_rights'

def inspect(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'policy use as_of inventory',OP)
    require(v['policy'] in ('block','flag') and story.ident(v['use']),OP,'Expected use scope and block or flag policy')
    today=date.fromisoformat(v['as_of'])
    hashes=trust.assets_of(p,root)
    issues=[];reviewed=[]
    inventory=v['inventory']
    require(inventory.keys()<=hashes.keys(),OP,'Undeclared project reference')
    for key,h in hashes.items():
        def flag(code,subject=None):issues.append(dict(asset=key,subject=subject,reason=code))
        if key not in inventory:
            flag('MISSING_INVENTORY')
            continue
        row=inventory[key]
        keys(row,'sha256 reviewed entries',OP)
        if h!=row.get('sha256'):flag('HASH_CHANGED')
        if row.get('reviewed') is not True:flag('UNREVIEWED_CONTENTS')
        entries=row.get('entries',[])
        if not any(q.get('kind')=='asset' for q in entries):flag('MISSING_ASSET_RIGHTS')
        for entry in entries:
            keys(entry,'id kind license consent uses expires evidence',OP)
            who=entry['id']
            require(entry['kind'] in ('face','voice','music','asset','sample','likeness') and isinstance(who,str) and who.strip(),OP,'Invalid subject')
            if entry.get('license')!='cleared':flag('LICENSE',who)
            if not isinstance(entry.get('evidence'),str) or not entry['evidence'].strip():flag('NO_REFERENCE',who)
            if entry['kind'] in ('face','voice','likeness') and entry.get('consent')!='granted':flag('CONSENT',who)
            if entry.get('consent') in ('revoked','denied'):flag('WITHDRAWN',who)
            require(isinstance(entry.get('uses'),list),OP,'Expected a list of permitted uses')
            if v['use'] not in entry['uses']:flag('SCOPE',who)
            if entry.get('expires') and date.fromisoformat(entry['expires'])<today:flag('EXPIRED',who)
            reviewed.append(dict(asset=key,subject=entry))
    block=bool(issues) and v['policy']=='block'
    t['choices'][OP]=dict(policy=v['policy'],use=v['use'],as_of=v['as_of'],issues=issues,
                          blocked=block,reviewed=reviewed,origin='Declared inventory only. No automatic rights determination.')
    require(not (publishing and block),OP,'Resolve the flagged rights before delivery','RIGHTS_BLOCKED',issues=issues)
story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(inspect)
