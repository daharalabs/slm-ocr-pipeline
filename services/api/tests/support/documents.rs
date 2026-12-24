//! The documents the contract suite submits, and the requests that carry them,
//! as `contract-suite/src/slm_ocr_contract/suite/documents.py` builds them.

use std::fmt::Write as _;

use super::root;

/// The limit on a document (C5), and the body every target accepts (C14).
pub const DOCUMENT_LIMIT: usize = 10 * 1024 * 1024;
pub const BODY_ALLOWANCE: usize = DOCUMENT_LIMIT + 64 * 1024;

const BOUNDARY: &str = "contract-suite-boundary-7d5b1c3f";
pub const MULTIPART: &str = "multipart/form-data; boundary=contract-suite-boundary-7d5b1c3f";

/// A fixture document from `contracts/examples/documents/`.
pub fn fixture(name: &str) -> Vec<u8> {
    let path = root().join("contracts/examples/documents").join(name);
    std::fs::read(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

/// One part of a multipart body. It is a file part if it has a filename.
#[derive(Clone)]
pub struct Part {
    name: Option<&'static str>,
    data: Vec<u8>,
    filename: Option<String>,
    media_type: Option<String>,
    /// Further parameters of its `Content-Disposition`, as bytes.
    parameters: Vec<u8>,
}

/// A part that is a field, not a file.
pub fn field(name: &'static str, data: impl Into<Vec<u8>>) -> Part {
    Part {
        name: Some(name),
        data: data.into(),
        filename: None,
        media_type: None,
        parameters: Vec::new(),
    }
}

/// A part whose `Content-Disposition` has `parameters` alone, written as they
/// are, each with its `;`: its `name` and `filename` too, if it has any.
pub fn disposed(parameters: &[u8], data: impl Into<Vec<u8>>) -> Part {
    Part {
        name: None,
        ..field("", data)
    }
    .with_parameters(parameters)
}

/// A file part.
pub fn file(name: &'static str, data: impl Into<Vec<u8>>, filename: &str) -> Part {
    Part {
        filename: Some(filename.to_owned()),
        media_type: Some("application/octet-stream".to_owned()),
        ..field(name, data)
    }
}

/// The file part named `document`.
pub fn document(data: impl Into<Vec<u8>>) -> Part {
    file("document", data, "document")
}

impl Part {
    pub fn declared(mut self, filename: &str, media_type: &str) -> Self {
        self.filename = Some(filename.to_owned());
        self.media_type = Some(media_type.to_owned());
        self
    }

    /// With `parameters` written into its `Content-Disposition` as they are,
    /// each with its `;`, whether or not they are UTF-8.
    pub fn with_parameters(mut self, parameters: &[u8]) -> Self {
        self.parameters.extend_from_slice(parameters);
        self
    }
}

/// A `multipart/form-data` body, to be sent as [`MULTIPART`].
pub fn multipart(parts: &[Part]) -> Vec<u8> {
    let mut body = Vec::new();
    for part in parts {
        let mut head = format!("--{BOUNDARY}\r\nContent-Disposition: form-data");
        if let Some(name) = part.name {
            write!(head, "; name=\"{name}\"").unwrap();
        }
        if let Some(filename) = &part.filename {
            write!(head, "; filename=\"{filename}\"").unwrap();
        }
        body.extend_from_slice(head.as_bytes());
        body.extend_from_slice(&part.parameters);
        body.extend_from_slice(b"\r\n");
        if let Some(media_type) = &part.media_type {
            body.extend_from_slice(format!("Content-Type: {media_type}\r\n").as_bytes());
        }
        body.extend_from_slice(b"\r\n");
        body.extend_from_slice(&part.data);
        body.extend_from_slice(b"\r\n");
    }
    body.extend_from_slice(format!("--{BOUNDARY}--\r\n").as_bytes());
    body
}

/// The CRC of a PNG chunk (ISO 3309).
fn crc32(bytes: &[u8]) -> u32 {
    !bytes.iter().fold(!0_u32, |crc, byte| {
        (0..8).fold(crc ^ u32::from(*byte), |crc, _| {
            (crc >> 1) ^ (0xEDB8_8320 & (crc & 1).wrapping_neg())
        })
    })
}

/// A PNG that opens and is exactly `size` bytes long: the fixture PNG with a
/// chunk added that decoders skip.
pub fn png_of_size(size: usize) -> Vec<u8> {
    let png = fixture("image.png");
    // The last 12 bytes are the IEND chunk; a chunk adds 12 to its own data.
    let (head, end) = png.split_at(png.len() - 12);
    let data = size - png.len() - 12;
    let mut checked = b"paDd".to_vec();
    checked.resize(4 + data, 0);
    let mut large = head.to_vec();
    large.extend_from_slice(&u32::try_from(data).unwrap().to_be_bytes());
    large.extend_from_slice(&checked);
    large.extend_from_slice(&crc32(&checked).to_be_bytes());
    large.extend_from_slice(end);
    assert_eq!(large.len(), size);
    large
}

/// A PDF of this many blank pages.
pub fn pdf_of_pages(pages: usize) -> Vec<u8> {
    let kids: Vec<String> = (0..pages).map(|page| format!("{} 0 R", 3 + page)).collect();
    let mut objects = vec![
        "<< /Type /Catalog /Pages 2 0 R >>".to_owned(),
        format!(
            "<< /Type /Pages /Kids [{}] /Count {pages} >>",
            kids.join(" ")
        ),
    ];
    objects.extend(std::iter::repeat_n(
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] >>".to_owned(),
        pages,
    ));
    let mut pdf = "%PDF-1.7\n".to_owned();
    let mut offsets = Vec::new();
    for (number, object) in objects.iter().enumerate() {
        offsets.push(pdf.len());
        writeln!(pdf, "{} 0 obj\n{object}\nendobj", number + 1).unwrap();
    }
    let table = pdf.len();
    let size = objects.len() + 1;
    writeln!(pdf, "xref\n0 {size}\n0000000000 65535 f ").unwrap();
    for offset in offsets {
        writeln!(pdf, "{offset:010} 00000 n ").unwrap();
    }
    writeln!(
        pdf,
        "trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF"
    )
    .unwrap();
    pdf.into_bytes()
}
