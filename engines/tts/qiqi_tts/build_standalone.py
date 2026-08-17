"""
Build script to create a standalone Qiqi TTS module.

This script copies all required source files, pretrained models, and
Qiqi-specific voice weights from the GPT-SoVITS parent directory into
the `qiqi_tts/` folder.

This will result in a ~2.5GB portable folder that can be dropped
into any other Python project.
"""

import os
import shutil
import sys
from pathlib import Path

def get_size_format(b):
    if b < 1024: return f"{b} B"
    elif b < 1024**2: return f"{b/1024:.2f} KB"
    elif b < 1024**3: return f"{b/(1024**2):.2f} MB"
    else: return f"{b/(1024**3):.2f} GB"

def copy_tree_ignore_pycache(src, dst):
    """Copy directory tree while ignoring __pycache__ folders."""
    if not os.path.exists(dst):
        os.makedirs(dst)
    
    total_size = 0
    for item in os.listdir(src):
        if item == "__pycache__" or item.startswith("."):
            continue
            
        s = os.path.join(src, item)
        d = os.path.join(dst, item)
        
        if os.path.isdir(s):
            size = copy_tree_ignore_pycache(s, d)
            total_size += size
        else:
            shutil.copy2(s, d)
            total_size += os.path.getsize(s)
            
    return total_size

def copy_file(src, dst):
    """Copy a single file, ensuring destination directory exists."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return os.path.getsize(src)

def main():
    qiqi_dir = Path(os.path.abspath(os.path.dirname(__file__)))
    root_dir = qiqi_dir.parent.parent  # GPT-SoVITS root

    print(f"==================================================")
    print(f"Building Standalone Qiqi TTS package...")
    print(f"Source Root: {root_dir}")
    print(f"Dest Dir   : {qiqi_dir}")
    print(f"==================================================\n")

    src_dest = qiqi_dir / "src"
    weights_dest = qiqi_dir / "weights"
    
    # 1. Copy necessary GPT_SoVITS source modules
    source_modules = [
        "GPT_SoVITS/AR",
        "GPT_SoVITS/BigVGAN",
        "GPT_SoVITS/module",
        "GPT_SoVITS/text",
        "GPT_SoVITS/feature_extractor",
        "GPT_SoVITS/TTS_infer_pack",
        "GPT_SoVITS/eres2net",
        "GPT_SoVITS/f5_tts",
        "GPT_SoVITS/configs",
        "tools",  # contains i18n, audio_sr.py, etc
    ]
    
    print("--- Copying Python Source Code ---")
    total_src_size = 0
    for mod in source_modules:
        src = root_dir / mod
        if src.exists():
            print(f"Copying {mod} -> src/")
            # Create matching path structure inside src/
            dst = src_dest / mod
            size = copy_tree_ignore_pycache(src, dst)
            total_src_size += size
            print(f"  + {get_size_format(size)}")
    
    # Copy standalone root source files
    extra_files = [
        "GPT_SoVITS/process_ckpt.py",
        "GPT_SoVITS/sv.py",
        "GPT_SoVITS/utils.py",
    ]
    for file in extra_files:
        src = root_dir / file
        if src.exists():
            print(f"Copying {file} -> src/")
            dst = src_dest / file
            size = copy_file(src, dst)
            total_src_size += size
    
    print(f"Total Source Code Size: {get_size_format(total_src_size)}\n")

    # 2. Copy pretrained models and Qiqi weights
    print("--- Copying Pretrained Models & Voice Weights ---")
    models = {
        "Pretrained BERT": "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large",
        "Pretrained HuBERT": "GPT_SoVITS/pretrained_models/chinese-hubert-base",
        "SV Model": "GPT_SoVITS/pretrained_models/sv",
        "Qiqi GPT Weights": "GPT_weights_v2ProPlus/Qiqi Voice Model-e50.ckpt",
        "Qiqi SoVITS Weights": "SoVITS_weights_v2Pro/Qiqi Voice Model_e25_s350.pth"
    }
    
    total_model_size = 0
    for name, path in models.items():
        src = root_dir / path
        if not src.exists():
            print(f"❌ ERROR: Could not find {path}")
            continue
            
        dst = weights_dest / Path(path).name
        print(f"Copying {name} ({dst.name}) ...")
        
        if src.is_dir():
            size = copy_tree_ignore_pycache(src, dst)
        else:
            size = copy_file(src, dst)
            
        total_model_size += size
        print(f"  + {get_size_format(size)}")
        
    print(f"Total Models Size: {get_size_format(total_model_size)}\n")
    
    # Add empty __init__.py files down the tree so it acts as a package
    for root, dirs, files in os.walk(src_dest):
        init_file = os.path.join(root, "__init__.py")
        if not os.path.exists(init_file):
            with open(init_file, "w") as f:
                f.write("# Auto-generated init\n")
                
    # Create empty init for weights too
    with open(weights_dest / "__init__.py", "w") as f:
        f.write("# Weights directory\n")

    grand_total = total_src_size + total_model_size
    print(f"==================================================")
    print(f"✅ Build Complete!")
    print(f"Total Package Size: {get_size_format(grand_total)}")
    print(f"==================================================")
    print(f"Next steps:")
    print("1. Update config.yaml to point to local ./weights/ directory")
    print("2. Update tts_engine.py & __init__.py to import from local ./src/")


if __name__ == "__main__":
    main()
