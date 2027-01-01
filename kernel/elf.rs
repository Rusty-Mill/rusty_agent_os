//! M1 static executable subset. Fixed offsets; no relocations or guest pointers.
pub struct Image<'a> {
    pub code: &'a [u8],
    pub data: &'a [u8],
}

fn word(bytes: &[u8], at: usize) -> Option<u64> {
    Some(u64::from_le_bytes(bytes.get(at..at + 8)?.try_into().ok()?))
}

fn segment(bytes: &[u8], at: usize, flags: u64, offset: usize, va: u64) -> Option<&[u8]> {
    let file = word(bytes, at + 32)?;
    let memory = word(bytes, at + 40)?;
    if word(bytes, at)? != (1 | (flags << 32)) // PT_LOAD and exact permissions
        || word(bytes, at + 8)? != offset as u64
        || word(bytes, at + 16)? != va
        || word(bytes, at + 24)? != va
        || word(bytes, at + 48)? != 4096
        || file == 0 || file > memory || memory > 4096
    {
        return None;
    }
    bytes.get(offset..offset + file as usize)
}

pub fn parse(bytes: &[u8]) -> Option<Image<'_>> {
    if bytes.len() > 12288
        || bytes.get(..16)? != b"\x7fELF\x02\x01\x01\0\0\0\0\0\0\0\0\0"
        || word(bytes, 16)? != 0x0000_0001_003e_0002 // version 1, AMD64, ET_EXEC
        || word(bytes, 24)? != 0xd000
        || word(bytes, 32)? != 64
        || bytes.get(48..58)? != [0, 0, 0, 0, 64, 0, 56, 0, 2, 0]
    {
        return None;
    }
    Some(Image {
        code: segment(bytes, 64, 5, 4096, 0xd000)?,
        data: segment(bytes, 120, 6, 8192, 0x35000)?,
    })
}
