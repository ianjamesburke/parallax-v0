import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from parallax.cli import app
from parallax.front_half import import_media, check_folder
from parallax.storyboard_package import write_package


def make_project(tmp_path):
    (tmp_path / 'references').mkdir()
    (tmp_path / 'storyboard-package').mkdir()
    (tmp_path / 'script.txt').write_text('One two three.\n')
    (tmp_path / 'brief.yaml').write_text(yaml.safe_dump({'goal': 'Story', 'script': {'scenes': [{'index': 0, 'vo_text': 'One two three.', 'prompt': 'A quiet landscape', 'generation_method': 'external'}]}}))


def test_text_only_timing_and_pdf(tmp_path, monkeypatch):
    make_project(tmp_path)
    def no_renderer():
        raise AssertionError("text-only must not look for an HTML renderer")
    monkeypatch.setattr('parallax.storyboard_package.find_pdf_renderer', no_renderer)
    result = write_package(tmp_path / 'brief.yaml', tmp_path, tmp_path / 'storyboard-package', pdf=True, text_only=True)
    scene = yaml.safe_load((tmp_path / 'storyboard-package/scenes.yaml').read_text())['scenes'][0]
    assert scene['scene_id'] == 'Scene_01'
    assert scene['duration_s'] == 1 and scene['min_usable_s'] == 2
    assert result['pdf_renderer'] == 'builtin'
    assert Path(result['pdf']).read_bytes().startswith(b'%PDF-')
    assert not result['missing_assets']
    assert 'Generation prompt' in (tmp_path / 'storyboard-package/storyboard.html').read_text()


def test_import_and_validation(tmp_path):
    make_project(tmp_path)
    source = tmp_path / 'incoming'
    source.mkdir()
    (source / 'Scene_01_hash.mp4').write_bytes(b'1')
    (source / 'Scene_01_other.mp4').write_bytes(b'2')
    imported = import_media(str(tmp_path), str(source))
    assert [x['filename'] for x in imported['takes']] == ['Scene_01.mp4', 'Scene_01_take02.mp4']
    assert imported['takes'][0]['source_filename'] == 'Scene_01_hash.mp4'
    assert any(e.get('id') == 'ambiguous_take' for e in check_folder(str(tmp_path))['findings'])
    (tmp_path / 'script.txt').write_text('Different words')
    result = CliRunner().invoke(app, ['check', '--folder', str(tmp_path), '--json'])
    assert result.exit_code != 0
    assert any(e['id'] == 'script_mismatch' for e in json.loads(result.stdout)['findings'])


def test_guide_teaches_front_half():
    result = CliRunner().invoke(app, ['guide'])
    text = result.stdout
    for phrase in ('brief.yaml', 'parallax check --folder PROJECT', 'storyboard --folder PROJECT --text-only --pdf', 'human for approval BEFORE any animated scene/video generation or other paid video spend', 'assets import', '--stage media', 'before handoff'):
        assert phrase in text


def test_check_exit_codes(tmp_path):
    make_project(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ['check', '--folder', str(tmp_path), '--json'])
    assert result.exit_code == 0
    assert any(f["id"] == "external_style_reference" and f["severity"] == "warning" for f in json.loads(result.stdout)["findings"])
    (tmp_path / 'script.txt').write_text('wrong')
    result = runner.invoke(app, ['check', '--folder', str(tmp_path), '--json'])
    assert result.exit_code == 2
    assert all({'id', 'severity', 'message', 'fix'} <= set(f) for f in json.loads(result.stdout)['findings'])


def test_media_duration_check(tmp_path, monkeypatch):
    import subprocess
    make_project(tmp_path)
    media = tmp_path / 'parallax/assets'
    media.mkdir(parents=True)
    (media / 'Scene_01.mp4').write_bytes(b'clip')
    monkeypatch.setattr('shutil.which', lambda _: '/usr/bin/ffprobe')
    monkeypatch.setattr('subprocess.run', lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, '1.5\n', ''))
    result = check_folder(str(tmp_path), 'media')
    assert any(f['id'] == 'clip_short' for f in result['findings'])
    assert result['exit_code'] == 2


def test_external_methods_and_brand_gates(tmp_path):
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    for method in ('external', 'direct_clip', 'provided'):
        data['script']['scenes'][0]['generation_method'] = method
        path.write_text(yaml.safe_dump(data))
        result = check_folder(tmp_path)
        assert result['exit_code'] == 0
        assert any(f['id'] == 'external_style_reference' for f in result['findings'])
    data['script']['scenes'][0]['prompt'] = 'Show the product logo'
    path.write_text(yaml.safe_dump(data))
    result = check_folder(tmp_path)
    assert result['exit_code'] == 0
    assert not any(f['id'].startswith('brand_ref_') for f in result['findings'])
    assert all('resolve the decision' not in f['fix'].lower() for f in result['findings'])


def test_text_only_presentation(tmp_path):
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    data['title'] = 'My project'
    data['script']['scenes'][0]['prompt'] = 'Invoices.'
    path.write_text(yaml.safe_dump(data))
    write_package(path, tmp_path, tmp_path / 'storyboard-package', text_only=True)
    html = (tmp_path / 'storyboard-package/storyboard.html').read_text()
    assert 'Scene 01</h2>' in html
    assert '“One two three.”' in html
    assert 'Invoices.' in html
    assert 'Scene_01 · external clip' not in html
    assert 'Scene 01 · no image yet' in html and 'frame-mat' in html
    assert 'None' not in html


def test_explicit_brand_reference_statuses(tmp_path):
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    scene = data['script']['scenes'][0]
    scene['prompt'] = 'A WellyBox app screen with logo'
    scene['brand_ref'] = {'status': 'missing', 'note': 'WellyBox app screen'}
    path.write_text(yaml.safe_dump(data))
    result = check_folder(tmp_path)
    assert result['exit_code'] == 0
    assert any(f['id'] == 'reference_missing' and f['severity'] == 'warning' for f in result['findings'])
    assert CliRunner().invoke(app, ['check', '--folder', str(tmp_path), '--json']).exit_code == 0
    assert any('Scene 01' in f['message'] and 'WellyBox app screen' in f['message'] for f in result['findings'])
    write_package(path, tmp_path, tmp_path / 'storyboard-package', text_only=True)
    assert 'Needs brand reference' not in (tmp_path / 'storyboard-package/storyboard.html').read_text()
    scene['brand_ref'] = {'status': 'supplied', 'paths': ['references/official/app.png']}
    path.write_text(yaml.safe_dump(data))
    result = check_folder(tmp_path)
    assert result['exit_code'] == 2
    assert any(f['id'] == 'reference_file' and f['severity'] == 'error' and 'references/official/app.png' in f['message'] for f in result['findings'])
    assert CliRunner().invoke(app, ['check', '--folder', str(tmp_path), '--json']).exit_code == 2
    (tmp_path / 'references/official').mkdir()
    (tmp_path / 'references/official/app.png').write_bytes(b'image')
    assert check_folder(tmp_path)['exit_code'] == 0
    scene['brand_ref'] = {'status': 'not_needed'}
    data['goal'] = 'A vertical WellyBox ad'
    for prompt in ('logo', 'packaging', 'app screen', 'product shot', 'WellyBox on screen'):
        scene['prompt'] = prompt
        path.write_text(yaml.safe_dump(data))
        result = check_folder(tmp_path)
        assert result['exit_code'] == 0
        assert not any(f['id'].startswith('brand_ref_') for f in result['findings'])


def test_shared_style_and_guide(tmp_path):
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    data['visual_style'] = 'Distinctive shared style'
    data['script']['scenes'][0]['storyboard_title'] = 'Hidden title'
    path.write_text(yaml.safe_dump(data))
    write_package(path, tmp_path, tmp_path / 'storyboard-package', text_only=True)
    html = (tmp_path / 'storyboard-package/storyboard.html').read_text()
    assert html.count('Distinctive shared style') == 1
    assert 'Hidden title' not in html
    guide = CliRunner().invoke(app, ['guide']).stdout
    assert 'EVERY scene' not in guide and 'references/official/' in guide and 'email inbox' in guide


def test_text_only_frame_uses_still_and_scene_aspect(tmp_path):
    from PIL import Image
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    scene = data['script']['scenes'][0]
    scene['aspect'] = '16:9'
    scene['still_path'] = 'still.png'
    Image.new('RGB', (16, 9), 'red').save(tmp_path / 'still.png')
    path.write_text(yaml.safe_dump(data))
    write_package(path, tmp_path, tmp_path / 'storyboard-package', text_only=True)
    html = (tmp_path / 'storyboard-package/storyboard.html').read_text()
    assert 'aspect-ratio: 16 / 9' in html
    assert '<img ' in html and 'Scene 01 · no image yet' not in html


def test_builtin_pdf_unicode_and_one_page_per_scene(tmp_path, monkeypatch):
    import builtins
    import re
    make_project(tmp_path)
    path = tmp_path / 'brief.yaml'
    data = yaml.safe_load(path.read_text())
    data['script']['scenes'][0]['vo_text'] = '“Café” — déjà vu'
    data['script']['scenes'].append({'index': 1, 'vo_text': 'Second scene', 'prompt': 'A view', 'generation_method': 'external'})
    path.write_text(yaml.safe_dump(data, allow_unicode=True))
    real_import = builtins.__import__
    def guarded_import(name, *args, **kwargs):
        if name.startswith('weasyprint'):
            raise AssertionError('WeasyPrint must not be imported')
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded_import)
    monkeypatch.setattr('shutil.which', lambda _: None)
    monkeypatch.setenv('PATH', '')
    result = write_package(path, tmp_path, tmp_path / 'storyboard-package', pdf=True, text_only=True)
    pdf = Path(result['pdf']).read_bytes()
    assert result['pdf_renderer'] == 'builtin'
    assert len(pdf) > 1000 and pdf.startswith(b'%PDF-')
    assert len(re.findall(rb'/Type\s*/Page\b', pdf)) == 3
    assert b'/FontFile2' in pdf


def test_review_shares_only_one_pdf():
    for args in (['guide'], ['guide', 'front_half']):
        text = CliRunner().invoke(app, args).stdout
        for phrase in ('Share ONLY the storyboard PDF', 'one attachment', 'short summary of open flags',
                       'Stills go inside the PDF', 'Do not post individual stills or scene images in chat unless the requester asks'):
            assert phrase in text
        assert 'PDF and stills' not in text


@pytest.mark.parametrize('text_only', [True, False])
@pytest.mark.parametrize('with_stills', [True, False])
def test_storyboard_review_metadata_all_renderings(tmp_path, monkeypatch, text_only, with_stills):
    import re
    import subprocess
    from PIL import Image

    make_project(tmp_path)
    Image.new('RGB', (90, 160), 'red').save(tmp_path / 'reference.png')
    data = {
        'goal': 'Review metadata',
        'references': [
            {'id': 'brand_ui', 'kind': 'app_ui', 'description': 'Official app screen', 'status': 'missing'},
            {'id': 'brand_logo', 'kind': 'logo', 'description': 'Official logo', 'status': 'supplied', 'paths': ['reference.png']},
        ],
        'script': {'scenes': [
            {'index': 0, 'vo_text': 'First.', 'prompt': 'A landscape', 'refs': ['brand_ui', 'brand_logo']},
            {'index': 1, 'vo_text': 'Second.', 'prompt': 'A graphic', 'scene_type': 'motion_graphic', 'clip_path': 'graphic.mp4', 'refs': ['brand_logo']},
            {'index': 2, 'vo_text': 'Third.', 'prompt': 'Supplied footage', 'generation_method': 'external'},
        ]},
    }
    if with_stills:
        for scene in data['script']['scenes']:
            scene['still_path'] = 'reference.png'
    path = tmp_path / 'brief.yaml'
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setattr('parallax.storyboard_package.find_pdf_renderer', lambda: None)
    result = write_package(path, tmp_path, tmp_path / 'storyboard-package', text_only=text_only, pdf=True)
    html = (tmp_path / 'storyboard-package/storyboard.html').read_text()
    assert re.findall(r'<h2>(Scene \d+)</h2>', html) == ['Scene 01', 'Scene 02', 'Scene 03']
    assert html.count('class="frame-mat"') == 3
    assert ('<img ' in html) == with_stills
    assert result['pdf_renderer'] == 'builtin'
    pdf_text = subprocess.run(['pdftotext', '-layout', result['pdf'], '-'], check=True, capture_output=True, text=True).stdout
    for output in (html, pdf_text):
        for phrase in ('generated shot', 'motion graphic', 'supplied clip', 'Scene type',
                       'Brand reference', 'brand_ui (missing)', 'brand_logo (supplied)',
                       'References not needed', 'References needed: Official app screen'):
            assert phrase in output
    pages = pdf_text.split('\f')
    assert len(pages) == 5  # cover + three scenes + trailing form feed
    assert 'References needed: Official app screen' in pages[0]
    for page, kind in zip(pages[1:4], ('generated shot', 'motion graphic', 'supplied clip')):
        assert kind in page and 'Brand reference' in page
    assert 'References needed:' in pages[1]
    assert 'References not needed' in pages[2] and 'References not needed' in pages[3]


@pytest.mark.parametrize('fields, expected', [
    ({'clip_path': 'locked.mp4'}, 'supplied clip'),
    ({'generation_method': 'provided'}, 'supplied clip'),
    ({'generation_method': 'direct_clip'}, 'supplied clip'),
    ({'generation_method': 'image_to_video'}, 'generated shot'),
    ({'generation_method': 'local_graphic'}, 'motion graphic'),
])
def test_review_scene_type_sources(fields, expected):
    from parallax.brief import BriefScene
    from parallax.storyboard import scene_type_label
    assert scene_type_label(BriefScene(index=0, vo_text='Hello', prompt='A view', **fields)) == expected
