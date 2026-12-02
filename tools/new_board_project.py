"""Scaffold a board project page: full-screen 3D board on top, the note sliding over it.

    pip install trimesh scipy networkx        (and cascadio for STEP input)
    python tools/new_board_project.py <slug> --board "<KiCad export .glb or .step>" \
        --title "USB to Optical Converter" --description "One-line summary." \
        [--tags "KiCad,USB,Fiber"] [--category ONGOING] [--color green] [--cover photo.webp]

What it does:
  1. projects/<slug>/board.glb   the KiCad export with solder and materials fixed (tools/pcb2glb.py)
  2. projects/<slug>/<slug>.md   the note, from Templates/Board Project.md (an existing note is kept)
  3. projects/projects.json      a new entry with "model": "board.glb", or "model" added to an existing one

New entries start with "visible": false, so the card stays off /projects/ until you flip it to true.
The page itself is already live at /projects/project.html?slug=<slug> for checking.
To refresh the model after a board change, run tools/pcb2glb.py on the new export.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))


def write_like(path, text, original=None):
    """Write text, keeping the original file's CRLF line endings if it had them."""
    if original is not None and '\r\n' in original:
        text = text.replace('\r\n', '\n').replace('\n', '\r\n')
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('slug', help='folder name under projects/, also the URL id (e.g. usb-optical-converter)')
    ap.add_argument('--board', required=True, help='KiCad 3D export: File -> Export -> GLB (or STEP)')
    ap.add_argument('--title', help='page and card title (required for a new project)')
    ap.add_argument('--description', default='', help='one-line summary for the card and the hero')
    ap.add_argument('--tags', default='KiCad', help='comma-separated card tags')
    ap.add_argument('--category', default='ONGOING', help='ONGOING, ACADEMIC, PUBLISHED, ...')
    ap.add_argument('--color', default='green', choices=['green', 'yellow', 'orange'], help='category badge colour')
    ap.add_argument('--cover', default=None, help='card image filename inside the project folder')
    ap.add_argument('--model-name', default='board.glb', help='filename for the prepared model')
    ap.add_argument('--force', action='store_true', help='overwrite an existing prepared model')
    args = ap.parse_args()

    folder = os.path.join(ROOT, 'projects', args.slug)
    os.makedirs(folder, exist_ok=True)

    # 1. model
    model_path = os.path.join(folder, args.model_name)
    if os.path.exists(model_path) and not args.force:
        raise SystemExit(f'{model_path} exists; pass --force to replace it')
    import pcb2glb
    pcb2glb.main(args.board, model_path)

    # 2. projects.json
    pj_path = os.path.join(ROOT, 'projects', 'projects.json')
    pj_raw = open(pj_path, encoding='utf-8', newline='').read()
    projects = json.loads(pj_raw)
    entry = projects.get(args.slug)
    if entry:
        entry['model'] = args.model_name
        entry['md'] = True
        title = entry.get('title', args.slug)
        description = entry.get('description', '')
        print(f'projects.json: added "model" to the existing "{args.slug}" entry')
    else:
        if not args.title:
            raise SystemExit('--title is required for a new project')
        title, description = args.title, args.description
        projects[args.slug] = {
            'title': title,
            'description': description,
            'cover': args.cover,
            'model': args.model_name,
            'tags': [t.strip() for t in args.tags.split(',') if t.strip()],
            'category': args.category,
            'catColor': args.color,
            'md': True,
            'visible': False,
        }
        print(f'projects.json: added "{args.slug}" as a draft (visible: false)')
    write_like(pj_path, json.dumps(projects, indent=4, ensure_ascii=False), pj_raw)

    # 3. note
    note_path = os.path.join(folder, args.slug + '.md')
    if os.path.exists(note_path):
        print(f'note: kept the existing {os.path.relpath(note_path, ROOT)}')
    else:
        template = open(os.path.join(ROOT, 'Templates', 'Board Project.md'), encoding='utf-8').read()
        note = template.replace('{{title}}', title).replace('{{description}}', description or '*One-line summary.*')
        write_like(note_path, note)
        print(f'note: created {os.path.relpath(note_path, ROOT)} from Templates/Board Project.md')

    print(f'\nPreview: /projects/project.html?slug={args.slug}')


if __name__ == '__main__':
    main()
