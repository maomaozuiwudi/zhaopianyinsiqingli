"""
照片隐私清理器 - 核心引擎
ScanThread 基类 + 元数据提取 + 清理 + 备份恢复
"""
import os
import shutil
import hashlib
import struct
import threading
import queue
from datetime import datetime

from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

SUPPORTED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp', '.webp'}
HEIC_EXTENSIONS = {'.heic', '.heif'}
ALL_EXTENSIONS = SUPPORTED_EXTENSIONS | HEIC_EXTENSIONS

PRIVACY_TAGS = {
    'GPSInfo', 'Make', 'Model', 'DateTimeOriginal', 'DateTimeDigitized',
    'Software', 'Copyright', 'Artist', 'CameraOwnerName', 'BodySerialNumber',
    'ImageDescription', 'XPAuthor', 'XPComment', 'XPKeywords', 'XPSubject', 'XPTitle',
    'SerialNumber', 'LensMake', 'LensModel', 'LensSerialNumber',
    'GPSLatitude', 'GPSLatitudeRef', 'GPSLongitude', 'GPSLongitudeRef',
    'GPSAltitude', 'GPSAltitudeRef', 'GPSDateStamp', 'GPSTimeStamp',
    'GPSProcessingMethod', 'GPSImgDirection', 'GPSImgDirectionRef',
    'GPSSpeed', 'GPSSpeedRef', 'GPSDestLatitude', 'GPSDestLongitude',
    'GPSDestBearing', 'HostComputer', 'OwnerName',
}
SAFE_EXIF_TAGS = {'Orientation'}


class ScanThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self._queue = queue.Queue()
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def is_cancelled(self):
        return self._cancelled

    def progress(self, percent, status=""):
        self._queue.put(("progress", percent, status))

    def result(self, data):
        self._queue.put(("result", data))

    def error(self, msg):
        self._queue.put(("error", msg))

    def poll(self):
        results = []
        while not self._queue.empty():
            try:
                results.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return results


def _parse_gps(gps_ifd):
    if not gps_ifd:
        return None
    gps = {}
    for key, val in gps_ifd.items():
        name = GPSTAGS.get(key, key)
        gps[name] = val

    def _to_decimal(values, ref):
        if not values or len(values) < 3:
            return None
        try:
            deg, min_, sec = float(values[0]), float(values[1]), float(values[2])
        except (ValueError, TypeError):
            return None
        decimal = deg + min_ / 60 + sec / 3600
        if ref in ('S', 'W'):
            decimal = -decimal
        return round(decimal, 6)

    lat = _to_decimal(gps.get('GPSLatitude'), gps.get('GPSLatitudeRef', 'N'))
    lon = _to_decimal(gps.get('GPSLongitude'), gps.get('GPSLongitudeRef', 'E'))
    alt = gps.get('GPSAltitude')
    if alt is not None:
        try:
            alt = float(alt)
        except (ValueError, TypeError):
            alt = None
    return {'lat': lat, 'lon': lon, 'alt': alt}


def extract_metadata(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    basename = os.path.basename(filepath)
    filesize = os.path.getsize(filepath)

    result = {
        'filename': basename, 'filepath': filepath, 'filesize': filesize,
        'format': ext.upper().lstrip('.'), 'mode': '', 'width': 0, 'height': 0,
        'exif': {}, 'has_gps': False,
        'gps_lat': None, 'gps_lon': None, 'gps_alt': None,
        'datetime_original': None, 'datetime_digitized': None,
        'camera_make': None, 'camera_model': None,
        'software': None, 'copyright': None, 'artist': None,
        'has_privacy_risk': False, 'privacy_tags': [],
        'exif_raw_count': 0, 'has_icc': False, 'icc_profile_size': 0,
        'orientation': None, 'heic_unsupported': False,
    }

    try:
        img = Image.open(filepath)
    except Exception as e:
        result['error'] = f'无法打开: {e}'
        return result

    result['mode'] = img.mode
    result['width'] = img.width
    result['height'] = img.height

    if ext in HEIC_EXTENSIONS:
        if img.format not in ('HEIF', 'HEIC', None) and result['width'] == 0:
            result['heic_unsupported'] = True
            result['error'] = 'HEIC格式需要 pillow-heif 插件'
            return result

    exif_data = {}
    orientation = None
    gps_result = None
    try:
        raw_exif = img._getexif()
        if raw_exif:
            result['exif_raw_count'] = len(raw_exif)
            for tag_id, value in raw_exif.items():
                tag_name = TAGS.get(tag_id, f'Tag_{tag_id}')
                if tag_name == 'GPSInfo' and isinstance(value, dict):
                    gps_result = _parse_gps(value)
                    exif_data[tag_name] = gps_result
                elif tag_name == 'Orientation':
                    orientation = value
                    exif_data[tag_name] = value
                else:
                    s = _tag_value_str(value)
                    exif_data[tag_name] = s
    except Exception:
        pass

    result['exif'] = exif_data
    result['orientation'] = orientation

    if gps_result:
        result['has_gps'] = True
        result['gps_lat'] = gps_result['lat']
        result['gps_lon'] = gps_result['lon']
        result['gps_alt'] = gps_result['alt']

    result['camera_make'] = _tag_value_str(exif_data.get('Make'))
    result['camera_model'] = _tag_value_str(exif_data.get('Model'))
    result['datetime_original'] = _tag_value_str(exif_data.get('DateTimeOriginal'))
    result['datetime_digitized'] = _tag_value_str(exif_data.get('DateTimeDigitized'))
    result['software'] = _tag_value_str(exif_data.get('Software'))
    result['copyright'] = _tag_value_str(exif_data.get('Copyright'))
    result['artist'] = _tag_value_str(exif_data.get('Artist'))

    privacy_tags = [t for t in PRIVACY_TAGS if t in exif_data]
    result['privacy_tags'] = privacy_tags
    result['has_privacy_risk'] = len(privacy_tags) > 0

    icc = img.info.get('icc_profile')
    if icc:
        result['has_icc'] = True
        result['icc_profile_size'] = len(icc)

    img.close()
    return result


def _tag_value_str(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8', errors='replace').rstrip('\x00').strip()
        except Exception:
            return str(value)[:200]
    s = str(value)
    return s[:200] if len(s) > 200 else s


def _build_orientation_exif(orientation):
    data = bytearray()
    data += b'II'
    data += b'\x2a\x00'
    data += b'\x08\x00\x00\x00'
    data += b'\x01\x00'
    data += b'\x12\x01'
    data += b'\x03\x00'
    data += b'\x01\x00\x00\x00'
    data += struct.pack('<H', orientation) + b'\x00\x00'
    data += b'\x00\x00\x00\x00'
    return bytes(data)


def clean_image(input_path, output_path, mode, original_orientation=None,
                original_icc=None, original_format=None):
    img = Image.open(input_path)
    fmt = (original_format or img.format or 'JPEG').upper()
    orientation = original_orientation
    icc = original_icc

    orientation = orientation or _get_orientation(img)
    if icc is None:
        icc = img.info.get('icc_profile')

    if mode == '完全清除':
        orientation = None
        icc = None

    save_kwargs = {}
    ext = os.path.splitext(output_path)[1].lower()

    if ext in ('.jpg', '.jpeg'):
        if orientation:
            save_kwargs['exif'] = _build_orientation_exif(orientation)
        else:
            save_kwargs['exif'] = b''
        if icc:
            save_kwargs['icc_profile'] = icc
        save_kwargs['quality'] = 95
    elif ext == '.png':
        save_kwargs['optimize'] = True
    elif ext in ('.tiff', '.tif'):
        save_kwargs['compression'] = 'tiff_adobe_deflate'
    elif ext == '.webp':
        save_kwargs['quality'] = 95
        if orientation:
            save_kwargs['exif'] = _build_orientation_exif(orientation)
    elif ext == '.bmp':
        pass

    img.save(output_path, **save_kwargs)
    img.close()


def _get_orientation(img):
    try:
        exif = img._getexif()
        if exif:
            return exif.get(0x0112)  # Orientation tag ID
    except Exception:
        pass
    return None


def get_backup_dir():
    appdata = os.environ.get('APPDATA', os.path.expanduser('~'))
    d = os.path.join(appdata, 'PhotoPrivacyCleaner', 'backups')
    os.makedirs(d, exist_ok=True)
    return d


def _hash_path(path):
    return hashlib.md5(path.encode('utf-8', errors='replace')).hexdigest()[:8]


def create_backup(filepath):
    d = get_backup_dir()
    h = _hash_path(filepath)
    name = os.path.basename(filepath)
    backup_path = os.path.join(d, f'{h}_{name}')
    counter = 1
    while os.path.exists(backup_path):
        stem, ext = os.path.splitext(name)
        backup_path = os.path.join(d, f'{h}_{stem}_{counter}{ext}')
        counter += 1
    shutil.copy2(filepath, backup_path)
    return backup_path


def restore_from_backup(backup_path, original_path):
    if not os.path.isfile(backup_path):
        raise FileNotFoundError(f'备份文件不存在: {backup_path}')
    shutil.copy2(backup_path, original_path)


def clean_backups(backup_paths):
    for p in backup_paths:
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


def determine_output_path(original, output_mode, output_dir=""):
    dirname = os.path.dirname(original)
    basename = os.path.basename(original)
    stem, ext = os.path.splitext(basename)

    if output_mode == '覆盖原文件':
        return original
    elif output_mode == '输出到新文件夹':
        return os.path.join(output_dir, basename)
    elif output_mode == '文件名加后缀':
        return os.path.join(dirname, f'{stem}_cleaned{ext}')
    return original


class PhotoScanThread(ScanThread):
    def __init__(self, filepaths):
        super().__init__()
        self.filepaths = filepaths
        self.results = []

    def run(self):
        total = len(self.filepaths)
        for i, fp in enumerate(self.filepaths):
            if self.is_cancelled():
                break
            try:
                meta = extract_metadata(fp)
            except Exception as e:
                meta = {
                    'filename': os.path.basename(fp),
                    'filepath': fp,
                    'error': str(e),
                    'has_privacy_risk': False,
                    'privacy_tags': [],
                    'has_gps': False,
                    'exif_raw_count': 0,
                }
            self.results.append(meta)
            self.progress(int((i + 1) / total * 100), os.path.basename(fp))
        self.result({'photos': self.results})


class PhotoCleanThread(ScanThread):
    def __init__(self, items, clean_mode, output_mode, output_dir=""):
        super().__init__()
        self.items = items
        self.clean_mode = clean_mode
        self.output_mode = output_mode
        self.output_dir = output_dir
        self.results = []

    def run(self):
        total = len(self.items)
        for i, item in enumerate(self.items):
            if self.is_cancelled():
                break
            fp = item['filepath']
            backup_path = ''
            output_path = ''
            try:
                output_path = determine_output_path(fp, self.output_mode, self.output_dir)
                if self.output_mode == '输出到新文件夹':
                    os.makedirs(os.path.dirname(output_path), exist_ok=True)
                backup_path = create_backup(fp)
                meta = item.get('meta', item)
                clean_image(
                    fp, output_path, self.clean_mode,
                    original_orientation=meta.get('orientation'),
                    original_icc=None,
                )
                self.results.append((fp, output_path, backup_path, True, ''))
            except Exception as e:
                self.results.append((fp, '', backup_path, False, str(e)))
            self.progress(int((i + 1) / total * 100), os.path.basename(fp))
        self.result({'cleaned': self.results})
