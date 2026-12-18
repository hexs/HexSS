import copy
from pathlib import Path
from typing import Iterable, Optional

import hexss
from hexss.labeler.augmentation import DEFAULT_AUG_CONFIG
from hexss.labeler.preprocessing import DEFAULT_PREPROCESS_CONFIG
from hexss.pyconfig import Config

DEFAULT_LABELER_DIR = Path(hexss.hexss_dir) / 'labeler'
USER_CONFIG_PATH = DEFAULT_LABELER_DIR / 'config.py'
DEFAULT_MEDIA_DIR = DEFAULT_LABELER_DIR / 'media_source'
DEFAULT_YOLO_DIR = DEFAULT_LABELER_DIR / 'yolo'


def get_default_user_config_path() -> Path:
    """Return `<hexss.hexss_dir>/labeler/config.py` resolved against current `hexss.hexss_dir`."""
    return Path(hexss.hexss_dir) / 'labeler' / 'config.py'


def ensure_config_defaults(cfg: Config) -> Config:
    """Populate missing default values on `cfg` using `hexss.pyconfig.Config` attribute assignment."""
    base_labeler_dir = Path(hexss.hexss_dir) / 'labeler'
    default_media_str = str(base_labeler_dir / 'media_source')
    legacy_yolo_str = str(base_labeler_dir / 'YOLO_detect')
    default_yolo_str = str(base_labeler_dir / 'yolo')
    legacy_ds = cfg.data_store if isinstance(cfg.data_store, dict) else {}

    if cfg.ipv4 is None: cfg.ipv4 = '0.0.0.0'
    if cfg.port is None: cfg.port = 2003
    if cfg.open_browser is None: cfg.open_browser = True
    if cfg.debug is None: cfg.debug = True

    if cfg.media_dir is None: cfg.media_dir = str(legacy_ds.get('media_dir') or default_media_str)
    if cfg.yolo_dir is None or str(cfg.yolo_dir) == legacy_yolo_str:
        legacy_ds_yolo = legacy_ds.get('yolo_dir')
        if legacy_ds_yolo and str(legacy_ds_yolo) != legacy_yolo_str:
            cfg.yolo_dir = str(legacy_ds_yolo)
        else:
            cfg.yolo_dir = default_yolo_str
    if cfg.recent_media_dirs is None: cfg.recent_media_dirs = [str(cfg.media_dir)]

    if cfg.allow_remote_dir_change is None: cfg.allow_remote_dir_change = False
    if cfg.max_upload_mb is None: cfg.max_upload_mb = 2048

    if cfg.export_workers is None: cfg.export_workers = 4
    if cfg.default_valid_ratio is None: cfg.default_valid_ratio = 0.2
    if cfg.default_predict_model is None: cfg.default_predict_model = 'yolo11m.pt'
    if cfg.default_predict_conf is None: cfg.default_predict_conf = 0.5
    if cfg.default_predict_imgsz is None: cfg.default_predict_imgsz = 640

    return cfg


def load_user_config(config_path: Optional[Path | str] = None) -> Config:
    """Load or initialize `<hexss.hexss_dir>/labeler/config.py` using `hexss.pyconfig.Config`."""
    target_path = Path(config_path) if config_path is not None else get_default_user_config_path()
    return ensure_config_defaults(Config(target_path))


def build_runtime_data_store(
        media_dir: Path | str | None = None,
        yolo_dir: Path | str | None = None,
        recent_media_dirs: Optional[Iterable[str]] = None,
        allow_remote_dir_change: Optional[bool] = None,
        max_upload_mb: Optional[int] = None,
        cfg: Optional[Config] = None,
        *,
        config_path: Path | str | None = None,
        export_workers: Optional[int] = None,
        default_valid_ratio: Optional[float] = None,
        default_predict_model: Optional[str] = None,
        default_predict_conf: Optional[float] = None,
        default_predict_imgsz: Optional[int] = None,
) -> dict:
    """Create a fresh in-memory runtime data_store separated from persisted Config."""
    if cfg is not None: ensure_config_defaults(cfg)

    resolved_media = Path(media_dir if media_dir is not None else (cfg.media_dir if cfg else DEFAULT_MEDIA_DIR))
    resolved_yolo = Path(yolo_dir if yolo_dir is not None else (cfg.yolo_dir if cfg else DEFAULT_YOLO_DIR))

    raw_recents = recent_media_dirs if recent_media_dirs is not None else (cfg.recent_media_dirs if cfg else None)
    recents = []
    for item in (raw_recents or [str(resolved_media)]):
        s = str(item).strip()
        if s and s not in recents:
            recents.append(s)
    if str(resolved_media) not in recents:
        recents.insert(0, str(resolved_media))

    resolved_allow_remote = bool(
        (cfg.allow_remote_dir_change if cfg else False)
        if allow_remote_dir_change is None else allow_remote_dir_change
    )
    resolved_max_upload = int(
        (cfg.max_upload_mb if cfg else 2048)
        if max_upload_mb is None else max_upload_mb
    )
    resolved_workers = max(1, int(
        (cfg.export_workers if cfg else 4)
        if export_workers is None else export_workers
    ))
    resolved_valid_ratio = max(0.0, min(0.95, float(
        (cfg.default_valid_ratio if cfg else 0.2)
        if default_valid_ratio is None else default_valid_ratio
    )))
    resolved_pred_model = str(
        (cfg.default_predict_model if cfg else 'yolo11m.pt')
        if default_predict_model is None else default_predict_model
    ).strip() or 'yolo11m.pt'
    resolved_pred_conf = max(0.01, min(1.0, float(
        (cfg.default_predict_conf if cfg else 0.5)
        if default_predict_conf is None else default_predict_conf
    )))
    resolved_pred_imgsz = max(32, int(
        (cfg.default_predict_imgsz if cfg else 640)
        if default_predict_imgsz is None else default_predict_imgsz
    ))
    open_browser_flag = bool(cfg.open_browser if cfg else True)
    resolved_cfg_path = Path(config_path) if config_path is not None else get_default_user_config_path()

    return {
        'running': True,
        'open_browser': open_browser_flag,
        '_cfg': cfg,
        'config_path': resolved_cfg_path,

        'media_dir': resolved_media,
        'yolo_dir': resolved_yolo,
        'recent_media_dirs': recents,
        'allow_remote_dir_change': resolved_allow_remote,
        'max_upload_mb': resolved_max_upload,
        'export_workers': resolved_workers,
        'default_valid_ratio': resolved_valid_ratio,
        'default_predict_model': resolved_pred_model,
        'default_predict_conf': resolved_pred_conf,
        'default_predict_imgsz': resolved_pred_imgsz,
        'media': None,

        'export_dataset': {
            'status': 'idle',
            'threading': None,
            'parameters': {
                'folder_name': 'detect/export_result',
                'output_path': resolved_yolo / 'detect' / 'export_result',
                'all': False,
                'input_path': '',
                'valid_ratio': resolved_valid_ratio,
                'workers': resolved_workers,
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
                'folder_name': 'detect/export_result',
                'model': resolved_pred_model,
                'epochs': 100,
                'imgsz': resolved_pred_imgsz,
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
                'model': resolved_pred_model,
                'conf': resolved_pred_conf,
                'imgsz': resolved_pred_imgsz,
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
