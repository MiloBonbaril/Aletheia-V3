//! Liens CUDA du build GPU.
//!
//! `transcribe-cpp-sys` lie ggml-cuda en statique, mais son manifeste de liens
//! (`lib/transcribe-link.json`) ne cite que `stdc++`, `m`, `pthread` et `dl` : les symboles
//! `cudaMalloc`, `cublasCreate`… restent indéfinis à l'édition de liens. On ajoute ici les
//! bibliothèques que ggml-cuda tire par CMake (`CUDA::cudart`, `CUDA::cublas`,
//! `CUDA::cublasLt`, `CUDA::cuda_driver`).
//! ponytail: liens dynamiques vers le toolkit installé, pas de copie statique. Le service tourne
//! sur la machine qui l'a compilé.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=CUDA_PATH");
    if std::env::var_os("CARGO_FEATURE_CUDA").is_none() {
        return;
    }
    let cuda = std::env::var("CUDA_PATH").unwrap_or_else(|_| "/opt/cuda".to_string());
    for dir in ["lib64", "lib", "targets/x86_64-linux/lib"] {
        let path = std::path::Path::new(&cuda).join(dir);
        if path.is_dir() {
            println!("cargo:rustc-link-search=native={}", path.display());
        }
    }
    for lib in ["cudart", "cublas", "cublasLt", "cuda"] {
        println!("cargo:rustc-link-lib=dylib={lib}");
    }
}
