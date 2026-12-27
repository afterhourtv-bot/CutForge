"""Recheck an extracted proof bundle against the actual movie bytes and XML."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
from cutforge import dovi,dovi_native as n,dovi_xml,trust
from cutforge.commands import execute


def verify(root):
    root=Path(root).resolve(strict=True)
    def load(name):
        return json.loads((root/name).read_bytes())
    def require(ok,message):
        n.check(ok,'verify_dovi',message,'PROOF_MISMATCH')
    def check_film(stem):
        fp=root/(stem+'.mp4')
        receipt=execute(root,dict(command='qc',path=fp.name+'.manifest.json'))
        require(receipt['frame_hashes']==base['frame_hashes'],stem+' changed a picture')
        return receipt
    proof=load('CutForge-Dovi-QC.json')
    base=execute(root,dict(command='qc',path='base.mp4.manifest.json'))
    require(base['output_sha256']==proof['original_master_sha256'],'Master SHA-256 mismatch')
    result=dict(verifier=dovi.VERIFIER,tools=n.versions(),official_dolby_verification='PENDING',
                artistic_trims='PENDING LICENSE',movies={})
    for stem in ('CutForge-Dovi-CM40','CutForge-Dovi-CM29','from-xml','from-json','from-hdr10plus','edited'):
        stats=proof['exports'][stem]
        qc=check_film(stem)
        ev=qc['dolby_vision']['open_source']
        rpu=root/(stem+'.bin')
        movie=root/(stem+'.mp4')
        require(stats['sha256']==qc['output_sha256'],stem+' SHA-256 mismatch')
        require(stats['rpu_sha256']==trust.content(rpu)==trust.content(root/(stem+'.extracted.bin')),
                stem+' RPU checksum mismatch')
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            frames=n.verify(rpu,folder,'verify_dovi',base['frames'])
            extraction=n.verify_stream(movie,rpu,folder/'movie.bin',base['frames'])
            require(extraction==ev['final_extraction'],stem+' final RPU mismatch')
            require(frames==load(stem+'.readback.json')['rpus'],stem+' parsed metadata mismatch')
            receipt=dict(**extraction,output_sha256=stats['sha256'])
            if 'xml_roundtrip' in ev:
                xml=root/(stem+'.xml')
                rt=ev['xml_roundtrip']
                require(trust.content(xml)==rt['xml_sha256'],stem+' XML checksum mismatch')
                regenerated=folder/'reimport.bin'
                spec=dovi_xml.validate_input(xml,load(stem+'.json'))
                n.generate(spec,regenerated,'verify_dovi')
                parsed=n.verify(regenerated,folder,'verify_dovi',base['frames'])
                delta=dovi_xml.compare(frames,parsed)
                require(delta['equal'] and rpu.read_bytes()==regenerated.read_bytes()
                        ==(root/(stem+'.reimported.bin')).read_bytes(),stem+' XML did not round-trip exactly')
                receipt.update(xml_sha256=rt['xml_sha256'],xml_reimport_bytes_identical=True,
                               changed_fields=delta['change_count'])
            result['movies'][stem]=receipt
    original=result['movies']['CutForge-Dovi-CM40']['output_sha256']
    require(check_film('repeat')['output_sha256']==original,'Fresh replay failed')
    require(check_film('restored')['output_sha256']==original,'Undo failed')
    for label in ('from-xml','from-json'):
        require(result['movies'][label]['output_sha256']==original,label+' differs from original')
    raw=execute(root,dict(command='dovi_inspect',path='injected.hevc'))
    require(raw['rpu_sha256']==trust.content(root/'stream.bin')==result['movies']['CutForge-Dovi-CM40']['rpu_sha256'],
            'Standalone HEVC extraction mismatch')
    a=execute(root,dict(command='dovi_analyze',path='base.mp4'))
    require(a==proof['delivery_qc']['dolby_vision']['open_source']['pixel_analysis'],'Pixel analysis changed')
    result.update(repeat_and_undo_sha256=original,annex_b_sha256=trust.content(root/'injected.hevc'),
                  remeasured_shots=a['shots'],decision='agent_review_required')
    return result


if __name__=='__main__':
    try:
        print(json.dumps(verify(sys.argv[1]),indent=2,allow_nan=False))
    except Exception as exc:
        print(json.dumps(dict(ok=False,failure=trust.fault(exc,'verify_dovi').detail),indent=2))
        raise SystemExit(1)
