from io import BytesIO

import pytest
from fontTools import subset, ttLib
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0
from pyhanko.pdf_utils.font.opentype import (
    GlyphAccumulator,
    GlyphAccumulatorFactory,
    PrebuiltFontSubset,
    _predrop_layout_tables,
)
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko_testing_commons.test_data.samples import MINIMAL, TEST_DIR

FONT_DIR = f'{TEST_DIR}/data/fonts'
NOTO_SANS = f'{FONT_DIR}/NotoSans-Regular.ttf'
NOTO_SANS_ARABIC = f'{FONT_DIR}/NotoSansArabic-Regular.ttf'
SOURCE_SERIF = f'{FONT_DIR}/SourceSerif4-Regular.otf'


def _add_kern_table(tt: ttLib.TTFont):
    kern = ttLib.newTable('kern')
    kern.version = 0
    subtable = KernTable_format_0()
    subtable.version = 0
    subtable.coverage = 1
    subtable.kernTable = {('A', 'V'): -50}
    kern.kernTables = [subtable]
    tt['kern'] = kern


def _subset_tables(font_file, *, predrop, with_kern=False, legacy_kern=False):
    tt = ttLib.TTFont(font_file, recalcTimestamp=False)
    if with_kern:
        _add_kern_table(tt)
    options = subset.Options(layout_closure=False)
    options.drop_tables += ['GPOS', 'GDEF', 'GSUB']
    options.retain_gids = True
    options.legacy_kern = legacy_kern
    if predrop:
        _predrop_layout_tables(tt, options)
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(gids=list(range(0, 200, 3)))
    subsetter.subset(tt)
    # TTFont is not a dict: keys() also lists tables that were not loaded
    tags = [tag for tag in tt.keys() if tag != 'GlyphOrder']  # noqa: SIM118
    return {tag: tt.getTableData(tag) for tag in tags}


@pytest.mark.parametrize(
    'font_file', [NOTO_SANS, NOTO_SANS_ARABIC, SOURCE_SERIF]
)
def test_predrop_layout_tables_same_subset(font_file):
    expected = _subset_tables(font_file, predrop=False)
    assert not {'GPOS', 'GSUB', 'GDEF'} & expected.keys()
    assert _subset_tables(font_file, predrop=True) == expected


@pytest.mark.parametrize('legacy_kern', [True, False])
def test_predrop_layout_tables_kern(legacy_kern):
    expected = _subset_tables(
        NOTO_SANS, predrop=False, with_kern=True, legacy_kern=legacy_kern
    )
    assert ('kern' in expected) == legacy_kern
    actual = _subset_tables(
        NOTO_SANS, predrop=True, with_kern=True, legacy_kern=legacy_kern
    )
    assert actual == expected


def test_predrop_layout_tables_keeps_tables_not_dropped():
    tt = ttLib.TTFont(NOTO_SANS)
    options = subset.Options()
    _predrop_layout_tables(tt, options)
    assert {'GPOS', 'GSUB', 'GDEF'} <= set(tt.keys())


def test_layout_tables_not_decompiled_when_subsetting(monkeypatch):
    # Subsetting should not need to decode the layout tables, since
    # they are dropped from the embedded subset anyway.
    def _fail(*_args, **_kwargs):
        raise AssertionError("layout table was decompiled")

    for tag in ('GPOS', 'GSUB', 'GDEF'):
        monkeypatch.setattr(ttLib.getTableClass(tag), 'decompile', _fail)

    w = IncrementalPdfFileWriter(BytesIO(MINIMAL))
    with open(NOTO_SANS, 'rb') as ffile:
        ga = GlyphAccumulator(w, ffile, font_size=10)
        ga.shape('Some text to embed')
        ga.prepare_write()
    df = ga.as_resource().get_object()['/DescendantFonts'][0].get_object()
    font_file = df['/FontDescriptor']['/FontFile2'].data
    assert {'GPOS', 'GSUB', 'GDEF'}.isdisjoint(
        ttLib.TTFont(BytesIO(font_file)).keys()
    )


LATIN_1 = ''.join(chr(c) for c in range(0x20, 0x7F)) + ''.join(
    chr(c) for c in range(0xA0, 0x100)
)


@pytest.fixture(scope='module')
def noto_sans_latin_1():
    return PrebuiltFontSubset(NOTO_SANS, LATIN_1)


def _embed(strings, prebuilt=None, **kwargs):
    w = IncrementalPdfFileWriter(BytesIO(MINIMAL))
    if prebuilt is None:
        with open(NOTO_SANS, 'rb') as ffile:
            ga = GlyphAccumulator(w, ffile, font_size=10, **kwargs)
            ops = [ga.shape(s).graphics_ops for s in strings]
            ga.prepare_write()
    else:
        ga = GlyphAccumulator(
            w, None, font_size=10, prebuilt_subset=prebuilt, **kwargs
        )
        ops = [ga.shape(s).graphics_ops for s in strings]
        ga.prepare_write()
    font = ga.as_resource().get_object()
    cidfont = font['/DescendantFonts'][0].get_object()
    descriptor = cidfont['/FontDescriptor']
    return {
        'ops': ops,
        'widths': [
            [int(w) for w in x] if isinstance(x, list) else int(x)
            for x in cidfont['/W']
        ],
        'to_unicode': font['/ToUnicode'].data,
        'descriptor': {
            k: v
            for k, v in descriptor.items()
            if k not in ('/FontName', '/FontFile2')
        },
        'font_program': descriptor['/FontFile2'].data,
    }


def _glyph_outlines(font_program, gids):
    tt = ttLib.TTFont(BytesIO(font_program))
    glyf = tt['glyf']
    order = tt.getGlyphOrder()
    return {gid: glyf[order[gid]].compile(glyf) for gid in gids if gid != 0}


@pytest.mark.parametrize('writing_direction', [None, 'ttb'])
@pytest.mark.parametrize(
    'strings',
    [
        ['Signed by: Jane Doe', 'Timestamp: 2024-01-01 12:00:00'],
        ['Assinado digitalmente por João Ação em 07/12/2026'],
        # ligatures, through the GSUB closure
        ['Raffaele Wolff, office affairs'],
    ],
)
def test_prebuilt_subset_used(noto_sans_latin_1, strings, writing_direction):
    expected = _embed(strings, writing_direction=writing_direction)
    actual = _embed(
        strings,
        prebuilt=noto_sans_latin_1,
        writing_direction=writing_direction,
    )
    assert actual['font_program'] == noto_sans_latin_1.font_program
    # Everything else is identical
    assert actual['ops'] == expected['ops']
    assert actual['widths'] == expected['widths']
    assert actual['to_unicode'] == expected['to_unicode']
    assert actual['descriptor'] == expected['descriptor']
    # ... and so are the outlines of the glyphs being used
    used = {
        gid
        for first, widths in zip(
            expected['widths'][::2], expected['widths'][1::2]
        )
        for gid in range(first, first + len(widths))
    }
    assert used <= noto_sans_latin_1.glyph_ids
    assert _glyph_outlines(actual['font_program'], used) == _glyph_outlines(
        expected['font_program'], used
    )


def test_prebuilt_subset_includes_ligatures(noto_sans_latin_1):
    tt = ttLib.TTFont(NOTO_SANS)
    assert tt.getGlyphID('f_f_i') in noto_sans_latin_1.glyph_ids
    assert tt.getGlyphID('Alpha') not in noto_sans_latin_1.glyph_ids


@pytest.mark.parametrize(
    'strings',
    [
        ['Greek: Ωμέγα'],
        ['Latin 1 first', 'then something else: €'],
        # multi-glyph cluster (g + combining diaeresis)
        ['Combining: g\u0308'],
    ],
)
def test_prebuilt_subset_fallback(noto_sans_latin_1, strings):
    expected = _embed(strings)
    actual = _embed(strings, prebuilt=noto_sans_latin_1)
    assert actual['font_program'] != noto_sans_latin_1.font_program
    assert len(actual['font_program']) == len(expected['font_program'])
    assert actual['ops'] == expected['ops']
    assert actual['widths'] == expected['widths']
    assert actual['to_unicode'] == expected['to_unicode']
    assert actual['descriptor'] == expected['descriptor']

    # the shared font was not touched by the fallback subsetting procedure
    shared_tt = noto_sans_latin_1._tt
    assert {'GPOS', 'GSUB', 'GDEF'} <= set(shared_tt.keys())
    assert (
        len(shared_tt.getGlyphOrder())
        == ttLib.TTFont(NOTO_SANS)['maxp'].numGlyphs
    )
    # ... so it's still usable
    again = _embed(['Back to Latin 1'], prebuilt=noto_sans_latin_1)
    assert again['font_program'] == noto_sans_latin_1.font_program


def test_prebuilt_subset_requires_truetype_outlines():
    with pytest.raises(ValueError, match='TrueType outlines'):
        PrebuiltFontSubset(SOURCE_SERIF, 'abc')


def test_prebuilt_subset_factory(noto_sans_latin_1):
    factory = GlyphAccumulatorFactory(
        NOTO_SANS, prebuilt_subset=noto_sans_latin_1
    )
    w = IncrementalPdfFileWriter(BytesIO(MINIMAL))
    engine = factory.create_font_engine(w)
    assert engine.shape('abc').graphics_ops == _embed(['abc'])['ops'][0]
    engine.prepare_write()
    w.write_in_place()

    r = PdfFileReader(w.prev.stream)
    font = r.get_object(engine.as_resource().reference)
    cidfont = font['/DescendantFonts'][0]
    font_file = cidfont['/FontDescriptor']['/FontFile2']
    assert font_file.data == noto_sans_latin_1.font_program
    assert font_file['/Filter'] == '/FlateDecode'


def test_prebuilt_subset_factory_font_mismatch(noto_sans_latin_1):
    with pytest.raises(ValueError, match='Prebuilt subset was created from'):
        GlyphAccumulatorFactory(
            NOTO_SANS_ARABIC, prebuilt_subset=noto_sans_latin_1
        )
