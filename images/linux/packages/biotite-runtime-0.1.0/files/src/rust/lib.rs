use pyo3::prelude::*;

#[pymodule]
fn rust(_m: &Bound<'_, PyModule>) -> PyResult<()> {
    Ok(())
}
