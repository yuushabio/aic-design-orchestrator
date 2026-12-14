# Source this to keep every cache inside ~/Workspace/tools/bag (nothing in ~/.cache, ~/.config, ~/.local).
export BAG_TOOLS=$HOME/Workspace/tools/bag
export MAMBA_ROOT_PREFIX=$BAG_TOOLS/mamba
export CONDA_PKGS_DIRS=$BAG_TOOLS/cache/conda-pkgs
export PIP_CACHE_DIR=$BAG_TOOLS/cache/pip
export UV_CACHE_DIR=$BAG_TOOLS/cache/uv
export npm_config_cache=$BAG_TOOLS/cache/npm
export XDG_CACHE_HOME=$BAG_TOOLS/cache/xdg
export XDG_CONFIG_HOME=$BAG_TOOLS/cache/xdg-config
export XDG_DATA_HOME=$BAG_TOOLS/cache/xdg-data
export MPLCONFIGDIR=$BAG_TOOLS/cache/mpl
export CONDARC=$BAG_TOOLS/condarc
export PATH=$BAG_TOOLS/bin:$PATH
