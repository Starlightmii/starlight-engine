from datetime import date
import json
import pytest
from desktop import music_chart as chart


def example():
    rows=[{"position":p,"item":{"@type":"MusicRecording","name":f"Track {p}","byArtist":{"name":f"Artist {p}"}}}
          for p in (8,2,3)]
    payload={"@type":"ItemList","url":chart.URL,"itemListElement":rows}
    return ('<p class="chart-page__subtitle">Week of December 8, 2026</p>'
            '<script type="application/ld+json">'+json.dumps(payload)+'</script>').encode()


def test_current_chart_preserves_source_ranks_and_requires_model_selection():
    week,tracks=chart.parse_chart(example(),date(2026,12,12))
    assert week==date(2026,12,8)
    assert [x.rank for x in tracks]==[2,3,8]
    assert chart.model_rank("8",tracks).title=="Track 8"
    assert chart.model_rank("1",tracks) is None
    assert chart.model_rank("8 and play more",tracks) is None


def test_stale_or_nonchart_data_is_not_used():
    with pytest.raises(ValueError,match="not current"):
        chart.parse_chart(example(),date(2027,1,1))
    with pytest.raises(ValueError,match="not include"):
        chart.parse_chart(b"Access denied",date(2026,12,12))


def test_metadata_requires_title_match_and_rejects_regional_language():
    track=chart.Track(6,"गुलाबी नगर","Performers")
    assert not chart.plausible_hindi_video(track,{"title":"गुलाबी नगर - Magahi Song","author":"Label"})
    assert not chart.plausible_hindi_video(track,{"title":"Different track","author":"Label"})
    assert chart.plausible_hindi_video(chart.Track(10,"Fixture (From Film)","Artist"),
                                       {"title":"Fixture • official Hindi video","author":"Label"})
