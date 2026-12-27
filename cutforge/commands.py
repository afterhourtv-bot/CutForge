"""The same local, declarative commands for CLI, MCP and the browser bridge."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile

from . import __version__, media


# Exactly one set of arguments per command for all transports.
_FIELDS = {
    "quote": ("project","calibration"),
    "queue": ("project",""),
    "presets": ("",""),
    "qc": ("path",""),
    "imf_verify": ("path",""),
    "runtime": ("",""),
    "health": ("", ""),
    "trim_preview": ("project operations at","radius"),
    "track_window": ("data",""),
    "archive": ("project out",""),
    "gallery": ("project id name at out",""),
    "trim_review": ("project",""),
    "dolby_analysis": ("project","apply_trims"),
    "import": ("path out","rate relink"),
    "export_otio": ("project out",""),
    "ingest": ("path", "rate"),
    "proxies": ("project divisor", ""),
    "dry_run": ("project", "operations"),
    "read": ("project", ""),
    "undo": ("project out", "count"),
    "submit": ("project out", ""),
    "feedback": ("path", ""),
    "scopes": ("project at", ""),
    "list": ("", ""),
    "inspect": ("path", ""),
    "analyze": ("path", "start duration step"),
    "track": ("path box", "start duration"),
    "stabilize": ("path", "start duration radius"),
    "scene": ("path out", ""),
    "init": ("path out", ""),
    "create": ("data out", ""),
    "validate": ("project", ""),
    "frame": ("project", "at out"),
    "review": ("project", "at out"),
    "edit": ("project operations out", ""),
    "render": ("project out", ""),
}


from . import assist,dovi
_FIELDS.update(assist.FIELDS)
_FIELDS.update(dovi.FIELDS)
from . import story
_FIELDS.update(story.FIELDS)
for _key in ('dry_run','edit','create','validate','undo','submit','render','quote'):
    _req,_opt=_FIELDS[_key]
    _FIELDS[_key]=(_req,_opt+' output')


def _path(root, value, extensions, new=False):
    if (not isinstance(value, str) or not value.strip() or "\\" in value
            or any(part.startswith(".") for part in Path(value).parts)):
        raise ValueError("Expected a visible, relative file path")
    path = media.local(root, value, exists=not new)
    if extensions is not None and path.suffix.lower() not in extensions:
        raise ValueError(f"Expected one of {sorted(extensions)}")
    if new:
        if path.exists() or (root / value).is_symlink():
            raise ValueError(f"Output already exists: {value}")
    elif not path.is_file():
        raise ValueError("Expected a regular file")
    return path


def _files(root):
    allowed = media.VIDEO | media.IMAGE | media.AUDIO | media.EXTRA | {".json",".bin",".rpu",".xml",".hevc",".h265",".265"}
    found = []
    for directory, dirs, names in os.walk(root):
        parent = Path(directory)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent/d).is_symlink())
        for name in sorted(names):
            p = parent / name
            if not name.startswith(".") and p.suffix.lower() in allowed and not p.is_symlink() and p.is_file():
                found.append(p.relative_to(root).as_posix())
    return {"files": found}


def _write(path, content):
    # Link complete bytes to a fresh name. No overwrite even if a second writer wins.
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".cutforge-") as d:
        tmp = Path(d) / "new"
        tmp.write_bytes(content)
        os.link(tmp, path)


def _read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def _preview(project, folder, at, review, jpg):
    from PIL import Image, ImageDraw
    from .engine import frame

    if type(at) is not int or not 0 <= at < project["frames"]:
        raise ValueError("Preview index outside project")
    indices = [at]
    metrics={}
    if review and project.get('scopes'):
        from .engine import Timeline
        from .scopes import measure,summary,timeline_matrix
        from .monitor import dashboard
        with Timeline(project,folder) as timeline:
            rgb=timeline.get(at)
            data,colors=measure(rgb,timeline_matrix(timeline))
        metrics['scopes']=summary(data)
        image=dashboard(rgb,data,colors,at)
    elif review:
        indices = list(range(max(0, at-2), min(project["frames"], at+3)))
        image = Image.new("RGB", (len(indices)*368, 332), "#101217")
        draw = ImageDraw.Draw(image)
        for n, index in enumerate(indices):
            tile = Image.fromarray(frame(project, folder, index))
            tile.thumbnail((360, 296), Image.Resampling.LANCZOS)
            x = n*368
            image.paste(tile, (x+(368-tile.width)//2, 4+(296-tile.height)//2))
            color = "#ffb971" if index == at else "#e0e3ed"
            draw.text((x+10, 310), f"FRAME  {index:06d}", color)
            if index == at:
                draw.rectangle((x+1, 1, x+366, 330), outline=color, width=2)
    else:
        image = Image.fromarray(frame(project, folder, at))
    data = BytesIO()
    image.save(data, "JPEG" if jpg else "PNG", quality=95, subsampling=0)
    return {**metrics, "at": at, "indices": indices, "width": image.width, "height": image.height}, data.getvalue()


def _execute(root: Path, data: dict) -> dict:
    """Execute one command within the supplied project folder, never arbitrary code."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected a project directory")
    if not isinstance(data, dict) or not isinstance(data.get("command"), str):
        raise ValueError("Expected a JSON object with command")
    cmd = data["command"]
    if cmd not in _FIELDS:
        raise ValueError(f"Unknown command. Choose from {', '.join(_FIELDS)}")
    required, optional = (set(s.split()) for s in _FIELDS[cmd])
    missing = required - data.keys()
    extra = data.keys() - required - optional - {"command"}
    if missing or extra:
        raise ValueError(f"{cmd} missing {sorted(missing)}, unsupported {sorted(map(str, extra))}")
    from . import trust,seeds
    routed=story.route(root,data)
    if routed is not None: return routed
    if cmd in ('import','export_otio'):
        from .interchange import convert
        return convert(root,data)
    if cmd=='track_window':
        from .motion import track_window
        mask,poses=track_window(data['data'])
        return {'mask':mask,'poses':poses}
    if cmd=='imf_verify':
        from . import imf
        return imf.verify(media.local(root,data['path']))
    if cmd=='runtime':
        from .runtime import describe
        return describe()
    if cmd=='presets':
        from . import jobs
        return {'profiles':{k:jobs.profile(k) for k in jobs.PROFILES}}
    if cmd=='qc':
        from .qc import get
        return get(root,data['path'])
    if cmd in dovi.FIELDS:
        return dovi.dispatch(root,data)
    if cmd in assist.FIELDS:
        return assist.dispatch(root,data)
    if cmd == "ingest":
        from .ingest import ingest
        _path(root,data['path'],media.VIDEO)
        return assist.with_scenes(root,ingest(root,data['path'],data.get('rate')))
    if cmd == "feedback":
        from .feedback import inspect_output
        return inspect_output(media.local(root,data['path']))
    if cmd == "health":
        return {"version": __version__, "commands": sorted(_FIELDS)}
    if cmd == "list":
        return _files(root)
    if cmd == "inspect":
        return media.probe(_path(root, data["path"], media.VIDEO | media.IMAGE | media.AUDIO))
    if cmd in ("analyze", "track", "stabilize"):
        from . import vision
        fn = {"analyze": vision.analyze, "track": vision.track, "stabilize": vision.stabilize}[cmd]
        path = _path(root, data["path"], media.VIDEO)
        return fn(path, **{k: v for k, v in data.items() if k not in ("command", "path")})
    if cmd == "scene":
        from .scene import render_scene
        path = _path(root, data["path"], {".json"})
        out = _path(root, data["out"], None, new=True)
        result = render_scene(_read(path), path.parent, out)
        return {**result, "directory": data["out"]}

    from . import engine,timecode
    from fractions import Fraction
    if cmd in ("init", "create", "edit", "undo"):
        log=[]; ingest_report={}
        from .edit import apply
        out = _path(root, data["out"], {".json"}, new=True)
        if cmd == "init":
            source = _path(root, data["path"], media.VIDEO | media.IMAGE)
            if not source.is_relative_to(out.parent):
                raise ValueError("Place the project above or alongside the source")
            if source.suffix.lower() in media.VIDEO:
                from .ingest import ingest
                details=assist.with_scenes(out.parent,ingest(out.parent,source.relative_to(out.parent).as_posix()))
                ingest_report={'ingest':details}
                source=media.local(out.parent,details['path'])
            project = engine.init_project(source, out.parent)
        elif cmd == "create":
            project = data["data"]
            if not isinstance(project, dict):
                raise ValueError("data must be a project object")
        else:
            path = _path(root, data["project"], {".json"})
            if path.parent != out.parent:
                raise ValueError("Keep timeline revisions in the same directory")
            ops=data['operations'] if cmd=='edit' else [{'op':'undo','count':data.get('count',1)}]
            project,log=trust.revise(_read(path),path.parent,ops,trust.history(path))
        project=seeds.normalize(project)
        try:
            report=engine.validate(project,out.parent)
        except Exception as exc:
            if cmd=='edit' and ops:
                raise trust.fault(exc,ops[-1]['op'],index=len(ops)-1) from exc
            raise
        trust.save_revision(out,project,log)
        return {**report,**ingest_report,'out':data['out'],'plan_hash':trust.digest(timecode.normalize(project,root=out.parent)),
                'undo_depth':len(log)}

    path = _path(root, data["project"], {".json"})
    raw=_read(path)
    if cmd=='trim_preview':
        from .preview import compare
        return compare(path,raw,data)
    if cmd=='proxies':
        from .proxies import create
        mapping=create(raw,path.parent,data['divisor'])
        return {'proxies':mapping,'operations':[{'op':'configure','values':{'proxies':mapping,'proxy_mode':True}}]}
    if cmd=='read':
        return {'project':raw,'operations':[e['operation'] for e in trust.history(path)],
                'plan_hash':trust.digest(seeds.normalize(timecode.normalize(raw,root=path.parent)))}
    if cmd=='dry_run':
        from .preflight import preflight
        ops=data.get('operations',[])
        report=preflight(raw,path.parent,ops,log=trust.history(path))
        if report['valid']:
            try:
                draft,_=trust.revise(raw,path.parent,ops,trust.history(path))
                report['summary']=engine.validate(seeds.normalize(draft),path.parent)
            except Exception as exc:
                report['valid']=False
                report['errors'].append(trust.fault(exc,'validate').detail)
        return report
    project=seeds.normalize(timecode.normalize(raw,root=path.parent))
    if cmd in ('archive','gallery','trim_review','dolby_analysis'):
        from .finishing import finish
        return finish(root,path,project,data)
    if cmd in ('quote','queue'):
        from . import jobs
        return jobs.run(root,path.parent,project,data)
    if cmd in ('render','submit'):
        return trust.submit(root,project,path.parent,data['out'],fresh=cmd=='render')
    summary=engine.validate(project,path.parent)
    if cmd=='validate':
        return summary
    if cmd=='scopes':
        from .feedback import frame_stats
        from .scopes import timeline_matrix
        at=trust.at_frame(project,data['at'])
        with engine.Timeline(project,path.parent) as tl:
            return {'at':at,'scopes':frame_stats(tl.get(at),timeline_matrix(tl))}
    out = _path(root, data["out"], {".png", ".jpg", ".jpeg"}, new=True) if "out" in data else None
    jpg = out is not None and out.suffix.lower() in (".jpg", ".jpeg")
    at=data.get("at",0)
    fps=Fraction(str(project["fps"]))
    if isinstance(at,str):
        at=timecode.parse(at,fps)
    report, image = _preview(project,path.parent,at,cmd=="review",jpg)
    if "timecode" in project:
        tc=project["timecode"]
        report["timecode"]=timecode.format_tc(timecode.parse(tc,fps)+at,fps,drop=';' in tc)
    if out is not None:
        _write(out, image)
        return {**report, "out": data["out"]}
    return {**report, "image": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}

def execute(root: Path, data: dict) -> dict:
    from .trust import Failure,fault
    try:
        return _execute(root,data)
    except Failure:
        raise
    except Exception as exc:
        cmd=data.get('command') if isinstance(data,dict) else None
        raise fault(exc,cmd if isinstance(cmd,str) else 'request') from exc
