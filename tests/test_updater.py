import hashlib

import pytest

from plexlm import updater as U

DEB = b'pretend debian package'
SHA = hashlib.sha256(DEB).hexdigest()
REL = {
    'tag_name': 'v9.1.0', 'html_url': 'https://github.com/o/r/releases/tag/v9.1.0',
    'assets': [
        {'name': 'plex-library-manager_9.1.0_all.deb', 'browser_download_url': 'https://dl/plex-library-manager_9.1.0_all.deb'},
        {'name': 'SHA256SUMS', 'browser_download_url': 'https://dl/SHA256SUMS'},
        {'name': 'install.sh', 'browser_download_url': 'https://dl/install.sh'},
    ],
}


class R:
    def __init__(self, status=200, data=None, content=b'', text=''):
        self.status_code, self._data, self.content, self.text = status, data, content, text

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, n):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class S:
    def __init__(self, release=REL, sums=None, deb=DEB):
        self.release, self.deb = release, deb
        self.sums = sums if sums is not None else f'{SHA}  plex-library-manager_9.1.0_all.deb\n'

    def get(self, url, **kw):
        if 'api.github.com' in url:
            return R(404) if self.release is None else R(data=self.release)
        if url.endswith('.deb'):
            return R(content=self.deb)
        if url.endswith('SHA256SUMS'):
            return R(text=self.sums)
        raise AssertionError(url)


def test_versions():
    assert U.parse_version('v1.10.2') == (1, 10, 2)
    assert U.is_newer('1.10.0', '1.9.9') and not U.is_newer('0.1.0', '0.1.0')


def test_latest_release():
    rel = U.latest_release('o/r', S())
    assert rel.version == '9.1.0' and rel.deb_url.endswith('_all.deb') and rel.sums_url.endswith('SHA256SUMS')
    with pytest.raises(U.UpdateError, match='no published release'):
        U.latest_release('o/r', S(release=None))


def test_download_is_verified(tmp_path):
    rel = U.latest_release('o/r', S())
    path = U.download_verified(rel, S(), str(tmp_path))
    assert open(path, 'rb').read() == DEB
    with pytest.raises(U.UpdateError, match='checksum'):
        U.download_verified(rel, S(deb=b'tampered'), str(tmp_path))
    with pytest.raises(U.UpdateError, match='does not list'):
        U.download_verified(rel, S(sums='abc  other.deb\n'), str(tmp_path))


def test_check_only_does_not_install(monkeypatch):
    assert 'is available' in U.self_update('o/r', install=False, session=S())
    old = dict(REL, tag_name='v0.0.1', assets=[dict(a, name=a['name'].replace('9.1.0', '0.0.1')) for a in REL['assets']])
    assert U.self_update('o/r', session=S(release=old)).startswith('up to date')


def test_install_runs_apt(monkeypatch, tmp_path):
    calls = []

    class Done:
        def __init__(self, rc=0, out=''):
            self.returncode, self.stdout, self.stderr = rc, out, ''

    def runner(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == 'dpkg-query':
            return Done(0, 'install ok installed')
        return Done(0)

    monkeypatch.setattr(U.os, 'geteuid', lambda: 0, raising=False)
    msg = U.self_update('o/r', session=S(), runner=runner, cache_dir=str(tmp_path))
    assert msg.endswith('-> 9.1.0')
    apt = calls[-1]
    assert apt[:3] == ['apt-get', 'install', '-y'] and apt[-1].endswith('plex-library-manager_9.1.0_all.deb')


def test_source_installs_are_not_touched(monkeypatch, tmp_path):
    monkeypatch.setattr(U.os, 'geteuid', lambda: 0, raising=False)

    class NotInstalled:
        returncode, stdout, stderr = 1, '', ''
    with pytest.raises(U.UpdateError, match='not installed from the .deb'):
        U.self_update('o/r', session=S(), runner=lambda *a, **k: NotInstalled(), cache_dir=str(tmp_path))
