fn main() {
    println!("cargo:rerun-if-changed=app.manifest");
    // hook / list / attach を端末から使えるよう console 版とし、画面だけのときは端末を開かない指定を足す
    let windows = tauri_build::WindowsAttributes::new().app_manifest(include_str!("app.manifest"));
    tauri_build::try_build(tauri_build::Attributes::new().windows_attributes(windows)).expect("tauri の準備に失敗しました");
}
