import copy
from pathlib import Path
from typing import Iterable, Optional

import hexss
from hexss.labeler.augmentation import DEFAULT_AUG_CONFIG
from hexss.labeler.preprocessing import DEFAULT_PREPROCESS_CONFIG

ipv4 = '0.0.0.0'
port = 2003
open_browser = True

DEFAULT_LABELER_DIR = Path(hexss.hexss_dir) / 'labeler'
DEFAULT_MEDIA_DIR = DEFAULT_LABELER_DIR / 'media_source'
DEFAULT_YOLO_DIR = DEFAULT_LABELER_DIR / 'YOLO_detect'


def build_runtime_data_store(
        media_dir: Path | str | None = None,
        yolo_dir: Path | str | None = None,
        recent_media_dirs: Optional[Iterable[str]] = None,
        allow_remote_dir_change: bool = False,
        max_upload_mb: int = 2048,
        cfg=None,
) -> dict:
    """Create a fresh in-memory runtime data_store separated from persisted Config."""
    resolved_media = Path(media_dir or DEFAULT_MEDIA_DIR)
    resolved_yolo = Path(yolo_dir or DEFAULT_YOLO_DIR)
    recents = []
    for item in (recent_media_dirs or [str(resolved_media)]):
        s = str(item).strip()
        if s and s not in recents:
            recents.append(s)
    if str(resolved_media) not in recents:
        recents.insert(0, str(resolved_media))

    return {
        'running': True,
        'open_browser': True,
        '_cfg': cfg,

        'media_dir': resolved_media,
        'yolo_dir': resolved_yolo,
        'recent_media_dirs': recents,
        'allow_remote_dir_change': bool(allow_remote_dir_change),
        'max_upload_mb': int(max_upload_mb),
        'media': None,

        'export_dataset': {
            'status': 'idle',
            'threading': None,
            'parameters': {
                'folder_name': 'export_result',
                'output_path': resolved_yolo / 'export_result',
                'all': False,
                'input_path': '',
                'valid_ratio': 0.2,
                'workers': 4,
                'preprocessing': copy.deepcopy(DEFAULT_PREPROCESS_CONFIG),
                'augmentation': copy.deepcopy(DEFAULT_AUG_CONFIG),
            },
            'result': {
                'percent': 0,
                'message': ''
            }
        },

        'training': {
            'status': 'idle',
            'threading': None,
            'process': None,
            'logs': [],
            '_last_transient': False,
            'save_dir': '',
            'metrics': {
                'box_loss': None,
                'cls_loss': None,
                'dfl_loss': None,
                'precision': None,
                'recall': None,
                'map50': None,
                'map50_95': None,
                'best_map50': None,
            },
            'parameters': {
                'folder_name': 'export_result',
                'model': 'yolo11m.pt',
                'epochs': 100,
                'imgsz': 640,
                'batch': 16,
                'patience': 50,
                'device': 'auto',
                'workers': 2,
                'name': 'train',
                'exist_ok': False,
                'project': 'runs',
            },
            'result': {
                'current_epoch': 0,
                'total_epochs': 0,
                'epoch_percent': 0,
                'remaining': {'hours': 0, 'minutes': 0, 'seconds': 0},
                'percent': 0,
                'message': ''
            }
        },
        'predict': {
            'status': 'idle',
            'threading': None,
            'parameters': {
                'source': '',
                'model': 'yolo11m.pt',
                'conf': 0.5,
                'imgsz': 640,
                'mode': 'frame',
                'frame_key': None,
                'overwrite': True,
            },
            'result': {
                'percent': 0,
                'processed': 0,
                'total': 0,
                'message': ''
            }
        }
    }


data_store = build_runtime_data_store()
