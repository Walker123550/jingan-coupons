"""Create a LOCAL PRIVATE env-import file. Never include it in the code package."""
import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True, type=Path)
    args = parser.parse_args()
    source = args.project / 'private'
    session = json.loads((source / 'session.json').read_text(encoding='utf-8-sig'))
    location = json.loads((source / 'location.json').read_text(encoding='utf-8-sig'))
    values = {'JINGAN_SESSION_JSON': json.dumps(session, ensure_ascii=False),
              'JINGAN_LOCATION_JSON': json.dumps(location, ensure_ascii=False),
              'JINGAN_ENABLE_SEND': 'false', 'JINGAN_START_SECONDS': '0',
              'JINGAN_ACCOUNT_LABEL': 'primary'}
    dest = Path(__file__).resolve().parent / 'private'
    dest.mkdir(exist_ok=True)
    output = dest / 'cloud-env.json'
    with output.open('w', encoding='utf-8') as stream:
        os.chmod(output, 0o600)
        json.dump(values, stream, ensure_ascii=False, indent=2)
    print('Private config written locally: ' + str(output))
    print('Contains token and actual location. Do not send in chat or include in ZIP.')


if __name__ == '__main__':
    main()
