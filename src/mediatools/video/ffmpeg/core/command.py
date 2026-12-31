from __future__ import annotations

import dataclasses
import os
import shlex
import subprocess
import typing
from pathlib import Path

from .errors import (
    FFMPEGCommandTimeoutError,
    FFMPEGExecutionError,
    FFMPEGNotFoundError,
    OutputFileIsEmptyError,
)

VideoStream: typing.TypeAlias = str
AudioStream: typing.TypeAlias = str
Stream: typing.TypeAlias = VideoStream | AudioStream
Duration: typing.TypeAlias = str
Time: typing.TypeAlias = str


LOGLEVEL_OPTIONS = typing.Literal['error', 'warning', 'info', 'quiet', 'panic']




@dataclasses.dataclass
class FFMPEG:
    """A dataclass for building and executing FFmpeg commands with type safety and structured configuration.
    
    This class provides a high-level interface for constructing FFmpeg commands using
    FFInput and FFOutput specifications. It handles command building, validation, and
    execution with proper error handling.
    
    Args:
        inputs: List of FFInput objects specifying input files and their options.
        outputs: List of FFOutput objects specifying output files and encoding parameters.
        filter_complex: Complex filter graph for advanced multi-input/output operations.
        loglevel: FFmpeg logging level ('error', 'warning', 'info', 'quiet', 'panic').
        hide_banner: Whether to hide the FFmpeg banner (default: True).
        nostats: Whether to disable statistics output (default: True).
        progress: File path for writing progress reports.
        other_args: Additional command arguments as (name, value) tuples.
        other_flags: Additional command flags as strings.
    
    Examples:
        Basic video compression:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("input.mp4")],
            ...     outputs=[ffoutput("output.mp4", c_v="libx264", crf=23, y=True)]
            ... )
            >>> result = cmd.run()
        
        Extract a video clip:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("movie.mp4", ss="00:01:30", t="00:00:10")],
            ...     outputs=[ffoutput("clip.mp4", y=True)]
            ... )
            >>> result = cmd.run()
        
        Create a thumbnail at specific time:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("video.mp4")],
            ...     outputs=[ffoutput("thumb.jpg", ss="00:00:05", vframes=1, y=True)]
            ... )
            >>> result = cmd.run()
        
        Resize video with aspect ratio preservation:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("input.mp4")],
            ...     outputs=[ffoutput("resized.mp4", v_f="scale=1280:720:force_original_aspect_ratio=decrease", y=True)]
            ... )
            >>> result = cmd.run()
        
        Convert to animated GIF with speed adjustment:
            >>> from .probe import probe
            >>> duration = probe("video.mp4").duration
            >>> target_duration = 10  # seconds
            >>> pts_factor = duration / target_duration
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("video.mp4")],
            ...     outputs=[ffoutput("animation.gif", 
            ...                      v_f=f"setpts=PTS/{pts_factor},fps=10,scale=500:-1:flags=lanczos",
            ...                      y=True)]
            ... )
            >>> result = cmd.run()
        
        Crop video to specific region:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("input.mp4")],
            ...     outputs=[ffoutput("cropped.mp4", v_f="crop=640:480:100:50", y=True)]
            ... )
            >>> result = cmd.run()
        
        Extract audio track:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("video.mp4")],
            ...     outputs=[ffoutput("audio.mp3", vn=True, c_a="libmp3lame", y=True)]
            ... )
            >>> result = cmd.run()
        
        Concatenate multiple videos:
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("video1.mp4"), ffinput("video2.mp4"), ffinput("video3.mp4")],
            ...     outputs=[ffoutput("combined.mp4", y=True)],
            ...     filter_complex="[0:v][0:a][1:v][1:a][2:v][2:a]concat=n=3:v=1:a=1[outv][outa]",
            ... )
            >>> # Note: outputs should map the filter outputs
            >>> cmd.outputs[0].args.maps = ["[outv]", "[outa]"]
            >>> result = cmd.run()
        
        Apply hardware acceleration (NVIDIA):
            >>> cmd = FFMPEG(
            ...     inputs=[ffinput("input.mp4", hwaccel="cuda")],
            ...     outputs=[ffoutput("output.mp4", c_v="h264_nvenc", preset="fast", y=True)]
            ... )
            >>> result = cmd.run()
    
    Returns:
        FFMPEGResult: Container with the executed command, subprocess result, and convenience properties.
    
    Raises:
        FileExistsError: When output files exist and y=False.
        FFMPEGExecutionError: When FFmpeg command fails during execution.
        FFMPEGCommandTimeoutError: When command exceeds specified timeout.
        FFMPEGNotFoundError: When FFmpeg executable is not found in PATH.
    """
    inputs: list[FFInput]
    outputs: list[FFOutput]

    # Global command options
    filter_complex: str|list[str]|None = dataclasses.field(default=None, metadata={'desc': 'Complex filter graph'})
    loglevel: LOGLEVEL_OPTIONS|None = dataclasses.field(default=None, metadata={"arg": "loglevel", 'desc': 'Set logging level'})
    hide_banner: bool = dataclasses.field(default=True, metadata={"flag": "hide_banner", 'desc': 'Hide banner'})
    nostats: bool = dataclasses.field(default=True, metadata={"flag": "nostats", 'desc': 'Disable stats'})
    progress: str|None = dataclasses.field(default=None, metadata={"arg": "progress", 'desc': 'Write progress report to file'})

    # Generic extensibility
    other_args: list[tuple[str,str]] = dataclasses.field(default_factory=list, metadata={'desc': 'Additional output arguments'})
    other_flags: list[str] = dataclasses.field(default_factory=list, metadata={'desc': 'Additional command flags'})

    def __post_init__(self):
        if isinstance(self.inputs, FFInput):
            self.inputs = [self.inputs]
        if isinstance(self.outputs, FFOutput):
            self.outputs = [self.outputs]

    def run(
        self,
        timeout: float|None = None,
        cwd: str|Path|None = None,
        env: str|Path|None = None,
        check_output_exists: bool = False,
    ) -> FFMPEGResult:
        '''Run the FFMPEG command with the provided parameters.'''
        for output in self.outputs:
            if output.args.y is not True and Path(output.path).exists():
                raise FileExistsError(f'Output file already exists: {output.path}. Pass y=True to overwrite.')

        result = FFMPEGResult(
            command=self, 
            result=run_ffmpeg_subprocess(self.build_command(), timeout=timeout, cwd=cwd, env=env)
        )
    
        if check_output_exists:
            for opath in result.output_files:
                if Path(opath).exists() and Path(opath).stat().st_size == 0: #if file does not exist, the output may not have been a path
                    raise OutputFileIsEmptyError(f"FFMPEG command completed but output file is empty: {opath}")
            
        return result
    
    def get_command(self) -> str:
        '''Return the FFMPEG command as a string.'''
        cmd = self.build_command()
        return ' '.join(shlex.quote(arg) for arg in cmd)

    def build_command(self) -> list[str]:
        '''Build the FFMPEG command as a list of strings using FFInput and FFOutput specifications.'''
        args = CmdArgs()
        for input_spec in self.inputs:
            args.extend(input_spec.to_args())

        args.extend(CmdArgs.from_field_metadatas(self))
        
        # handle complex filters
        if self.filter_complex is not None:
            if isinstance(self.filter_complex, str):
                args.add_arg('filter_complex', self.filter_complex)
            else:
                args.add_arg('filter_complex', ';'.join(self.filter_complex))
        
        args.add_args(self.other_args)
        args.add_flags(self.other_flags)

        for output_spec in self.outputs:
            args.extend(output_spec.to_args())

        return CmdArgs(["ffmpeg"] + args)

def ffmpeg(
    input: FFInput|None = None,
    inputs: list[FFInput]|None = None,

    output: FFOutput|None = None,
    outputs: list[FFOutput]|None = None,

    # Global command options
    filter_complex: str|list[str]|None = None,
    loglevel: LOGLEVEL_OPTIONS|None = None,
    hide_banner: bool = True,
    nostats: bool = True,
    progress: str|None = None,

    # Generic extensibility
    other_args: list[tuple[str,str]]|None = None,
    other_flags: list[str]|None = None
) -> FFMPEG:
    '''Create a new ffmpeg command with type safety and structured configuration.
    '''
    return FFMPEG(
        inputs=_parse_multi_items("input", single_item=input, multi_items=inputs),
        outputs=_parse_multi_items("output", single_item=output, multi_items=outputs),
        filter_complex=filter_complex,
        loglevel=loglevel,
        hide_banner=hide_banner,
        nostats=nostats,
        progress=progress,
        other_args=other_args if other_args is not None else [],
        other_flags=other_flags if other_flags is not None else []
    )

def _parse_multi_items(
    items_name: str,
    single_item: typing.Any | None = None,
    multi_items: typing.Sequence[typing.Any] | None = None
) -> list[typing.Any]:
    '''Parse single or multiple items into a list.'''
    if single_item is not None and multi_items is not None:
        raise ValueError('Cannot specify both single_item and multi_items.')
    
    if single_item is not None:
        return [single_item]
    
    if multi_items is not None:
        return list(multi_items)
    
    raise ValueError(f'Must specify either {items_name} or {items_name}s.')




@dataclasses.dataclass
class FFInputArgs:
    """Dataclass representing FFmpeg input specifications with comprehensive options.
    
    This class encapsulates all input-related FFmpeg options including file paths, codecs,
    timing, hardware acceleration, and format-specific settings. Each parameter corresponds
    directly to FFmpeg command-line arguments.
    
    Args:
        f: Input format override (FFmpeg: `-f`).
        t: Input duration limit in seconds or time format (FFmpeg: `-t`).
        ss: Input start time/seek position (FFmpeg: `-ss`).
        to: Input end time (FFmpeg: `-to`).
        itsoffset: Input timestamp offset in seconds (FFmpeg: `-itsoffset`).
        c_v: Video codec for input decoding (FFmpeg: `-c:v`).
        c_a: Audio codec for input decoding (FFmpeg: `-c:a`).
        
        # Video Input Options
        r: Input frame rate override (FFmpeg: `-r`).
        s: Input frame size as 'WxH' format (FFmpeg: `-s`).
        pix_fmt: Input pixel format (FFmpeg: `-pix_fmt`).
        aspect: Input aspect ratio override (FFmpeg: `-aspect`).
        vframes: Maximum number of video frames to read (FFmpeg: `-vframes`).
        top: Top field first flag for interlaced content (FFmpeg: `-top`).
        
        # Audio Input Options
        ar: Audio sample rate in Hz (FFmpeg: `-ar`).
        ac: Number of audio channels (FFmpeg: `-ac`).
        aframes: Maximum number of audio frames to read (FFmpeg: `-aframes`).
        vol: Audio volume adjustment, deprecated (FFmpeg: `-vol`).
        
        # Hardware Acceleration
        hwaccel: Hardware acceleration method like 'cuda', 'vaapi', 'qsv' (FFmpeg: `-hwaccel`).
        hwaccel_device: Specific hardware device to use (FFmpeg: `-hwaccel_device`).
        
        # Stream Selection
        map_metadata: Metadata mapping specification (FFmpeg: `-map_metadata`).
        map_chapters: Chapter mapping specification (FFmpeg: `-map_chapters`).
        
        # Input Format Specific
        probesize: Buffer size for format detection in bytes (FFmpeg: `-probesize`).
        analyzeduration: Analysis duration in microseconds (FFmpeg: `-analyzeduration`).
        fpsprobesize: Number of frames to probe for fps detection (FFmpeg: `-fpsprobesize`).
        safe: Enable safe file access for concat demuxer (FFmpeg: `-safe`).
        
        # Loop & Repeat
        loop: Loop input file, useful for images (FFmpeg: `-loop`).
        stream_loop: Loop input streams specified number of times (FFmpeg: `-stream_loop`).
        
        # Seeking & Timing
        accurate_seek: Enable accurate seeking at cost of speed (FFmpeg: `-accurate_seek`).
        seek_timestamp: Seek by timestamp instead of frame number (FFmpeg: `-seek_timestamp`).
        
        # Extensibility
        other_args: Additional input arguments as (name, value) tuples.
        other_flags: Additional input flags as strings.
    
    Examples:
        Basic input file:
            >>> input_spec = FFInput("video.mp4")
        
        Seek to specific time and duration:
            >>> input_spec = FFInput("movie.mp4", ss="00:01:30", t="00:00:10")
        
        Hardware accelerated input:
            >>> input_spec = FFInput("video.mp4", hwaccel="cuda")
        
        Image sequence with frame rate:
            >>> input_spec = FFInput("frame_%03d.jpg", r="25", f="image2")
        
        Loop image input:
            >>> input_spec = FFInput("background.jpg", loop=1, t="10")
    """
    f: str|None = dataclasses.field(default=None, metadata={"arg": "f", 'desc': 'Input format'})
    t: str|None = dataclasses.field(default=None, metadata={"arg": "t", 'desc': 'Input duration'})
    ss: str|None = dataclasses.field(default=None, metadata={"arg": "ss", 'desc': 'Input start time'})
    to: str|None = dataclasses.field(default=None, metadata={"arg": "to", 'desc': 'Input end time'})
    itsoffset: str|None = dataclasses.field(default=None, metadata={"arg": "itsoffset", 'desc': 'Input timestamp offset'})
    c_v: str|None = dataclasses.field(default=None, metadata={"arg": "c:v", 'desc': 'Video codec'})
    c_a: str|None = dataclasses.field(default=None, metadata={"arg": "c:a", 'desc': 'Audio codec'})

    # Video Input Options
    r: Time|None = dataclasses.field(default=None, metadata={"arg": "r", 'desc': 'Input frame rate'})
    s: str|None = dataclasses.field(default=None, metadata={"arg": "s", 'desc': 'Input frame size (WxH)'})
    pix_fmt: str|None = dataclasses.field(default=None, metadata={"arg": "pix_fmt", 'desc': 'Input pixel format'})
    aspect: str|None = dataclasses.field(default=None, metadata={"arg": "aspect", 'desc': 'Input aspect ratio'})
    vframes: int|None = dataclasses.field(default=None, metadata={"arg": "vframes", 'desc': 'Number of video frames to read'})
    top: int|None = dataclasses.field(default=None, metadata={"arg": "top", 'desc': 'Top field first'})

    # Audio Input Options
    ar: str|None = dataclasses.field(default=None, metadata={"arg": "ar", 'desc': 'Audio sample rate'})
    ac: int|None = dataclasses.field(default=None, metadata={"arg": "ac", 'desc': 'Audio channels'})
    aframes: int|None = dataclasses.field(default=None, metadata={"arg": "aframes", 'desc': 'Number of audio frames to read'})
    vol: str|None = dataclasses.field(default=None, metadata={"arg": "vol", 'desc': 'Audio volume (deprecated)'})

    # Hardware Acceleration (Input)
    hwaccel: str|None = dataclasses.field(default=None, metadata={"arg": "hwaccel", 'desc': 'Hardware acceleration method (cuda, vaapi, etc.)'})
    hwaccel_device: str|None = dataclasses.field(default=None, metadata={"arg": "hwaccel_device", 'desc': 'Hardware acceleration device'})

    # Stream Selection
    map_metadata: str|None = dataclasses.field(default=None, metadata={"arg": "map_metadata", 'desc': 'Map metadata'})
    map_chapters: str|None = dataclasses.field(default=None, metadata={"arg": "map_chapters", 'desc': 'Map chapters'})

    # Input Format Specific
    probesize: int|None = dataclasses.field(default=None, metadata={"arg": "probesize", 'desc': 'Probe size for format detection'})
    analyzeduration: int|None = dataclasses.field(default=None, metadata={"arg": "analyzeduration", 'desc': 'Analysis duration in microseconds'})
    fpsprobesize: int|None = dataclasses.field(default=None, metadata={"arg": "fpsprobesize", 'desc': 'Frames to probe for fps'})
    safe: int|None = dataclasses.field(default=None, metadata={"arg": "safe", 'desc': 'Safe file access (for concat demuxer)'})

    # Loop & Repeat
    loop: int|None = dataclasses.field(default=None, metadata={"arg": "loop", 'desc': 'Loop input (images/video)'})
    stream_loop: int|None = dataclasses.field(default=None, metadata={"arg": "stream_loop", 'desc': 'Loop input streams'})

    # Seeking & Timing
    accurate_seek: bool|None = dataclasses.field(default=None, metadata={"flag": "accurate_seek", 'desc': 'Enable accurate seeking'})
    seek_timestamp: bool|None = dataclasses.field(default=None, metadata={"flag": "seek_timestamp", 'desc': 'Seek by timestamp instead of frame'})

    # Generic extensibility
    other_args: list[tuple[str,str]] = dataclasses.field(default_factory=list)  # Additional output arguments
    other_flags: list[str] = dataclasses.field(default_factory=list)  # Additional command flags

    def to_args(self) -> CmdArgs:
        '''Convert the FFInput to a string representation for FFMPEG command.'''
        cmd = CmdArgs.from_field_metadatas(self)
        if self.other_args:
            cmd.add_args(self.other_args)
        if self.other_flags:
            cmd.add_flags(self.other_flags)
        return cmd

@dataclasses.dataclass
class FFInput:
    path: Path|str
    args: FFInputArgs = dataclasses.field(default_factory=FFInputArgs)

    def to_args(self) -> list[str]:
        cmd = self.args.to_args()
        cmd.add_arg('i', str(self.path))
        return cmd


def ffinput(
    path: str|Path,
    f: str|None = None,
    t: str|None = None,
    ss: str|None = None,
    to: str|None = None,
    itsoffset: str|None = None,
    c_v: str|None = None,
    c_a: str|None = None,
    # Video Input Options
    r: Time|None = None,
    s: str|None = None,
    pix_fmt: str|None = None,
    aspect: str|None = None,
    vframes: int|None = None,
    top: int|None = None,
    # Audio Input Options
    ar: str|None = None,
    ac: int|None = None,
    aframes: int|None = None,
    vol: str|None = None,
    # Hardware Acceleration (Input)
    hwaccel: str|None = None,
    hwaccel_device: str|None = None,
    # Stream Selection
    map_metadata: str|None = None,
    map_chapters: str|None = None,
    # Input Format Specific
    probesize: int|None = None,
    analyzeduration: int|None = None,
    fpsprobesize: int|None = None,
    safe: int|None = None,
    # Loop & Repeat
    loop: int|None = None,
    stream_loop: int|None = None,
    # Seeking & Timing
    accurate_seek: bool|None = None,
    seek_timestamp: bool|None = None,
    # Generic extensibility
    other_args: list[tuple[str,str]]|None = None,
    other_flags: list[str]|None = None,
) -> FFInput:
    """Create an FFInput object with comprehensive FFmpeg input options.
    
    This function provides a convenient interface for creating FFInput objects with all
    available FFmpeg input parameters. It wraps the FFInputArgs dataclass and provides
    a cleaner API for specifying input file configurations.
    
    Args:
        path: Input file path or URL.
        
        # Basic Input Options
        f: Input format override (e.g., 'mp4', 'avi', 'image2').
        t: Input duration limit in seconds or time format (e.g., '10', '00:00:10').
        ss: Input start time/seek position (e.g., '00:01:30', '90').
        to: Input end time (e.g., '00:02:00', '120').
        itsoffset: Input timestamp offset in seconds.
        c_v: Video codec for input decoding (e.g., 'libx264', 'h264').
        c_a: Audio codec for input decoding (e.g., 'aac', 'mp3').
        
        # Video Input Options
        r: Input frame rate override (e.g., '25', '30', '59.94').
        s: Input frame size as 'WxH' format (e.g., '1920x1080', '640x480').
        pix_fmt: Input pixel format (e.g., 'yuv420p', 'rgb24').
        aspect: Input aspect ratio override (e.g., '16:9', '4:3').
        vframes: Maximum number of video frames to read.
        top: Top field first flag for interlaced content (1 for top-field-first).
        
        # Audio Input Options
        ar: Audio sample rate in Hz (e.g., '48000', '44100').
        ac: Number of audio channels (e.g., 2 for stereo, 1 for mono).
        aframes: Maximum number of audio frames to read.
        vol: Audio volume adjustment (deprecated, use audio filters instead).
        
        # Hardware Acceleration
        hwaccel: Hardware acceleration method ('cuda', 'vaapi', 'qsv', 'videotoolbox').
        hwaccel_device: Specific hardware device to use (e.g., '0', '/dev/dri/renderD128').
        
        # Stream Selection
        map_metadata: Metadata mapping specification (e.g., '0', '-1').
        map_chapters: Chapter mapping specification (e.g., '0', '-1').
        
        # Input Format Specific
        probesize: Buffer size for format detection in bytes (e.g., 5000000).
        analyzeduration: Analysis duration in microseconds (e.g., 5000000).
        fpsprobesize: Number of frames to probe for fps detection.
        safe: Enable safe file access for concat demuxer (0 or 1).
        
        # Loop & Repeat
        loop: Loop input file, useful for images (1 to enable, -1 for infinite).
        stream_loop: Loop input streams specified number of times.
        
        # Seeking & Timing
        accurate_seek: Enable accurate seeking at cost of speed.
        seek_timestamp: Seek by timestamp instead of frame number.
        
        # Extensibility
        other_args: Additional input arguments as (name, value) tuples.
        other_flags: Additional input flags as strings.
    
    Returns:
        FFInput: Configured input specification for FFmpeg commands.
    
    Examples:
        Basic input file:
            >>> inp = ffinput("video.mp4")
        
        Seek to specific time and duration:
            >>> inp = ffinput("movie.mp4", ss="00:01:30", t="00:00:10")
        
        Hardware accelerated input:
            >>> inp = ffinput("video.mp4", hwaccel="cuda")
        
        Image sequence with frame rate:
            >>> inp = ffinput("frame_%03d.jpg", r="25", f="image2")
        
        Loop image input for 10 seconds:
            >>> inp = ffinput("background.jpg", loop=1, t="10")
        
        High-quality probing:
            >>> inp = ffinput("video.mkv", probesize=10000000, analyzeduration=10000000)
        
        Audio-only input with specific codec:
            >>> inp = ffinput("audio.flac", c_a="flac", ar="48000")
    """
    return FFInput(
        path=path if not isinstance(path, Path) else str(path),
        args=FFInputArgs(
            f=f,
            t=t,
            ss=ss,
            to=to,
            itsoffset=itsoffset,
            c_v=c_v,
            c_a=c_a,
            r=r,
            s=s,
            pix_fmt=pix_fmt,
            aspect=aspect,
            vframes=vframes,
            top=top,
            ar=ar,
            ac=ac,
            aframes=aframes,
            vol=vol,
            hwaccel=hwaccel,
            hwaccel_device=hwaccel_device,
            map_metadata=map_metadata,
            map_chapters=map_chapters,
            probesize=probesize,
            analyzeduration=analyzeduration,
            fpsprobesize=fpsprobesize,
            safe=safe,
            loop=loop,
            stream_loop=stream_loop,
            accurate_seek=accurate_seek,
            seek_timestamp=seek_timestamp,
            other_args=other_args,
            other_flags=other_flags,
        )
    )





@dataclasses.dataclass
class FFOutputArgs:
    """Dataclass representing FFmpeg output specifications with comprehensive encoding options.
    
    This class encapsulates all output-related FFmpeg options including file paths, codecs,
    quality settings, filters, and format specifications. Each parameter corresponds directly
    to FFmpeg command-line arguments for precise control over output encoding.
    
    Args:
        y: Overwrite output file if it exists (FFmpeg: `-y`).
        
        # Stream Selection & Mapping
        maps: List of stream mapping specifications like '0:v:0' (FFmpeg: `-map`).
        map_metadata: Metadata mapping from input (FFmpeg: `-map_metadata`).
        map_chapters: Chapter mapping from input (FFmpeg: `-map_chapters`).
        
        # Timing & Seeking
        ss: Start time offset for output (FFmpeg: `-ss`).
        t: Output duration, alias for duration (FFmpeg: `-t`).
        duration: Output duration in seconds or time format (FFmpeg: `-duration`).
        to: End time for output (FFmpeg: `-to`).
        
        # Video Output Options
        c_v: Video codec like 'libx264', 'libx265' (FFmpeg: `-c:v`).
        b_v: Video bitrate like '1000k', '2M' (FFmpeg: `-b:v`).
        crf: Constant rate factor for quality-based encoding 0-51 (FFmpeg: `-crf`).
        qscale_v: Video quality scale, lower is better (FFmpeg: `-q:v`).
        maxrate: Maximum bitrate for rate control (FFmpeg: `-maxrate`).
        bufsize: Buffer size for rate control (FFmpeg: `-bufsize`).
        framerate: Output frame rate (FFmpeg: `-r`).
        fps: Alternative frame rate specification (FFmpeg: `-fps`).
        s: Output frame size as 'WxH' format (FFmpeg: `-s`).
        aspect: Output aspect ratio (FFmpeg: `-aspect`).
        pix_fmt: Output pixel format like 'yuv420p' (FFmpeg: `-pix_fmt`).
        vframes: Number of video frames to output (FFmpeg: `-vframes`).
        keyint_min: Minimum GOP size (FFmpeg: `-keyint_min`).
        g: GOP size, keyframe interval (FFmpeg: `-g`).
        bf: Number of B-frames (FFmpeg: `-bf`).
        profile_v: Video profile like 'main', 'high' (FFmpeg: `-profile:v`).
        level: Video level specification (FFmpeg: `-level`).
        tune: Encoding tune like 'film', 'animation' (FFmpeg: `-tune`).
        
        # Audio Output Options
        c_a: Audio codec like 'aac', 'libmp3lame' (FFmpeg: `-c:a`).
        b_a: Audio bitrate like '128k', '320k' (FFmpeg: `-b:a`).
        ar: Audio sample rate in Hz (FFmpeg: `-ar`).
        ac: Number of audio channels (FFmpeg: `-ac`).
        vol: Audio volume adjustment (FFmpeg: `-vol`).
        aframes: Number of audio frames to output (FFmpeg: `-aframes`).
        profile_a: Audio profile specification (FFmpeg: `-profile:a`).
        qscale_a: Audio quality scale (FFmpeg: `-q:a`).
        
        # Filters
        v_f: Video filter chain like 'scale=1280:720' (FFmpeg: `-vf`).
        a_f: Audio filter chain like 'volume=0.5' (FFmpeg: `-af`).
        filter_complex: Complex filter graph for multi-input operations (FFmpeg: `-filter_complex`).
        
        # Format & Container Options
        format: Output format like 'mp4', 'avi', 'gif' (FFmpeg: `-f`).
        movflags: MOV/MP4 specific flags like 'faststart' (FFmpeg: `-movflags`).
        brand: Brand for MP4 container (FFmpeg: `-brand`).
        
        # Hardware Acceleration
        hwaccel: Hardware acceleration method (FFmpeg: `-hwaccel`).
        hwaccel_output_format: Hardware accelerated output format (FFmpeg: `-hwaccel_output_format`).
        vaapi_device: VAAPI device specification (FFmpeg: `-vaapi_device`).
        
        # Encoding Presets & Quality
        preset: Encoding preset like 'ultrafast', 'medium', 'slow' (FFmpeg: `-preset`).
        x264_params: x264-specific parameters (FFmpeg: `-x264_params`).
        x265_params: x265-specific parameters (FFmpeg: `-x265_params`).
        
        # Stream Control
        an: Disable audio streams (FFmpeg: `-an`).
        vn: Disable video streams (FFmpeg: `-vn`).
        sn: Disable subtitle streams (FFmpeg: `-sn`).
        dn: Disable data streams (FFmpeg: `-dn`).
        
        # Metadata
        metadata: Metadata key-value pairs for output file (FFmpeg: `-metadata`).
        
        # Subtitles
        scodec: Subtitle codec (FFmpeg: `-c:s`).
        
        # Threading & Performance
        threads: Number of encoding threads (FFmpeg: `-threads`).
        
        # Extensibility
        other_args: Additional output arguments as (name, value) tuples.
        other_flags: Additional output flags as strings.
    
    Examples:
        Basic video compression:
            >>> output = FFOutput("compressed.mp4", c_v="libx264", crf=23, overwrite=True)
        
        High quality with specific bitrate:
            >>> output = FFOutput("output.mp4", c_v="libx264", b_v="5M", 
            ...                   c_a="aac", b_a="128k", overwrite=True)
        
        Resize and convert to GIF:
            >>> output = FFOutput("animation.gif", v_f="scale=500:-1,fps=10", overwrite=True)
        
        Extract audio only:
            >>> output = FFOutput("audio.mp3", vn=True, c_a="libmp3lame", overwrite=True)
        
        Hardware accelerated encoding:
            >>> output = FFOutput("output.mp4", c_v="h264_nvenc", preset="fast", 
            ...                   crf=20, overwrite=True)
        
        Custom metadata:
            >>> output = FFOutput("video.mp4", c_v="libx264", 
            ...                   metadata={"title": "My Video", "artist": "Author"}, overwrite=True)
    """
    y: bool|None = dataclasses.field(default=None, metadata={"desc": 'Overwrite output file if it exists (-y). When False or None, -n is used instead.'})
    
    # Stream Selection & Mapping
    maps: list[Stream] = dataclasses.field(default_factory=list, metadata={"desc": 'Stream mapping specifications'})
    map_metadata: str|None = dataclasses.field(default=None, metadata={"arg": "map_metadata", "desc": "Map metadata from input"})
    map_chapters: str|None = dataclasses.field(default=None, metadata={"arg": "map_chapters", "desc": "Map chapters from input"})

    # Timing & Seeking
    ss: Time|None = dataclasses.field(default=None, metadata={"arg": "ss", "desc": "Start time offset"})
    t: Time|None = dataclasses.field(default=None, metadata={"arg": "t", "desc": "Duration (alias for duration)"})
    duration: Duration|None = dataclasses.field(default=None, metadata={"arg": "duration", "desc": "Duration"})
    to: Time|None = dataclasses.field(default=None, metadata={"arg": "to", "desc": "End time"})

    # Video Output Options
    c_v: str|None = dataclasses.field(default=None, metadata={"arg": "c:v", "desc": "Video codec (c:v)"})
    b_v: str|None = dataclasses.field(default=None, metadata={"arg": "b:v", "desc": "Video bitrate (b:v)"})
    crf: int|None = dataclasses.field(default=None, metadata={"arg": "crf", "desc": "Constant rate factor"})
    q_v: int|None = dataclasses.field(default=None, metadata={"arg": "q:v", "desc": "Video quality scale (q:v)"})
    maxrate: str|None = dataclasses.field(default=None, metadata={"arg": "maxrate", "desc": "Maximum bitrate"})
    bufsize: str|None = dataclasses.field(default=None, metadata={"arg": "bufsize", "desc": "Buffer size"})
    framerate: int|None = dataclasses.field(default=None, metadata={"arg": "r", "desc": "Output frame rate (r)"})
    fps: str|None = dataclasses.field(default=None, metadata={"arg": "fps", "desc": "Frame rate (alternative to framerate)"})
    s: str|None = dataclasses.field(default=None, metadata={"arg": "s", "desc": "Output frame size (WxH)"})
    aspect: str|None = dataclasses.field(default=None, metadata={"arg": "aspect", "desc": "Output aspect ratio"})
    pix_fmt: str|None = dataclasses.field(default=None, metadata={"arg": "pix_fmt", "desc": "Output pixel format"})
    vframes: int|None = dataclasses.field(default=None, metadata={"arg": "vframes", "desc": "Number of video frames to output"})
    keyint_min: int|None = dataclasses.field(default=None, metadata={"arg": "keyint_min", "desc": "Minimum GOP size"})
    g: int|None = dataclasses.field(default=None, metadata={"arg": "g", "desc": "GOP size"})
    bf: int|None = dataclasses.field(default=None, metadata={"arg": "bf", "desc": "B-frames"})
    profile_v: str|None = dataclasses.field(default=None, metadata={"arg": "profile:v", "desc": "Video profile"})
    level: str|None = dataclasses.field(default=None, metadata={"arg": "level", "desc": "Video level"})
    tune: str|None = dataclasses.field(default=None, metadata={"arg": "tune", "desc": "Encoding tune (film, animation, etc.)"})

    # Audio Output Options
    c_a: str|None = dataclasses.field(default=None, metadata={"arg": "c:a", "desc": "Audio codec (c:a)"})
    b_a: str|None = dataclasses.field(default=None, metadata={"arg": "b:a", "desc": "Audio bitrate (b:a)"})
    ar: str|None = dataclasses.field(default=None, metadata={"arg": "ar", "desc": "Audio sample rate"})
    ac: int|None = dataclasses.field(default=None, metadata={"arg": "ac", "desc": "Audio channels"})
    vol: str|None = dataclasses.field(default=None, metadata={"arg": "vol", "desc": "Audio volume"})
    aframes: int|None = dataclasses.field(default=None, metadata={"arg": "aframes", "desc": "Number of audio frames to output"})
    profile_a: str|None = dataclasses.field(default=None, metadata={"arg": "profile:a", "desc": "Audio profile"})
    q_a: int|None = dataclasses.field(default=None, metadata={"arg": "q:a", "desc": "Audio quality scale (q:a)"})

    # Filters
    v_f: str|None = dataclasses.field(default=None, metadata={"arg": "vf", "desc": "Video filter chain"})
    a_f: str|None = dataclasses.field(default=None, metadata={"arg": "af", "desc": "Audio filter chain"})
    filter_complex: str|None = dataclasses.field(default=None, metadata={"arg": "filter_complex", "desc": "Complex filter graph"})

    # Format & Container Options
    f: str|None = dataclasses.field(default=None, metadata={"arg": "f", "desc": "Output format (f)"})
    movflags: str|None = dataclasses.field(default=None, metadata={"arg": "movflags", "desc": "MOV/MP4 specific flags"})
    brand: str|None = dataclasses.field(default=None, metadata={"arg": "brand", "desc": "Brand for MP4"})

    # Hardware Acceleration (Output)
    hwaccel: str|None = dataclasses.field(default=None, metadata={"arg": "hwaccel", "desc": "Hardware acceleration method"})
    hwaccel_output_format: str|None = dataclasses.field(default=None, metadata={"arg": "hwaccel_output_format", "desc": "Hardware accelerated output format"})
    vaapi_device: str|None = dataclasses.field(default=None, metadata={"arg": "vaapi_device", "desc": "VAAPI device"})

    # Encoding Presets & Quality
    preset: str|None = dataclasses.field(default=None, metadata={"arg": "preset", "desc": "Encoding preset (ultrafast, fast, medium, etc.)"})
    x264_params: str|None = dataclasses.field(default=None, metadata={"arg": "x264_params", "desc": "x264 specific parameters"})
    x265_params: str|None = dataclasses.field(default=None, metadata={"arg": "x265_params", "desc": "x265 specific parameters"})

    # Two-pass encoding
    pass_: int|None = dataclasses.field(default=None, metadata={"arg": "pass", "desc": "Encoding pass number (1 or 2)"})
    passlogfile: str|None = dataclasses.field(default=None, metadata={"arg": "passlogfile", "desc": "Logfile prefix for two-pass encoding"})

    # Stream Control
    an: bool = dataclasses.field(default=False, metadata={"flag": "an", "desc": "Disable audio streams (an)"})
    vn: bool = dataclasses.field(default=False, metadata={"flag": "vn", "desc": "Disable video streams (vn)"})
    sn: bool = dataclasses.field(default=False, metadata={"flag": "sn", "desc": "Disable subtitle streams (sn)"})
    dn: bool = dataclasses.field(default=False, metadata={"flag": "dn", "desc": "Disable data streams (dn)"})

    # Metadata
    metadata: dict[str, str] = dataclasses.field(default_factory=dict, metadata={"desc": "Metadata key-value pairs"})
    
    # Subtitles
    c_s: str|None = dataclasses.field(default=None, metadata={"arg": "c:s", "desc": "Subtitle codec (c:s)"})

    # Threading & Performance
    threads: int|None = dataclasses.field(default=None, metadata={"arg": "threads", "desc": "Number of threads"})

    # Generic extensibility
    other_args: list[tuple[str,str]] = dataclasses.field(default_factory=list, metadata={"desc": "Additional output arguments"})
    other_flags: list[str] = dataclasses.field(default_factory=list, metadata={"desc": "Additional command flags"})

    def to_args(self) -> CmdArgs:
        '''Convert the FFOutput to arguments for FFMPEG command.'''
        args = CmdArgs.from_field_metadatas(self)

        # Always pass -y or -n to prevent interactive prompts
        if self.y:
            args.add_flag('y')
        else:
            args.add_flag('n')
        
        # Handle maps separately since it's a list
        for map_spec in self.maps:
            args.add_arg('map', map_spec)
        
        # Handle metadata separately since it needs special formatting
        if self.metadata:
            for key, value in self.metadata.items():
                args.add_arg('metadata', f'{key}={value}')
        
        # Generic extensibility
        if self.other_args:
            args.add_args(self.other_args)
        if self.other_flags:
            args.add_flags(self.other_flags)
        
        
        return args

@dataclasses.dataclass
class FFOutput:
    path: Path|str
    args: FFOutputArgs = dataclasses.field(default_factory=FFOutputArgs)

    def to_args(self) -> CmdArgs:
        cmd = self.args.to_args()
        cmd.append(str(self.path))
        return cmd


def ffoutput(
    path: str|Path,
    # Overwrite
    y: bool|None = None,
    # Stream Selection & Mapping
    maps: list[Stream]|None = None,
    map_metadata: str|None = None,
    map_chapters: str|None = None,
    # Timing & Seeking
    ss: Time|None = None,
    t: Time|None = None,
    duration: Duration|None = None,
    to: Time|None = None,
    # Video Output Options
    c_v: str|None = None,
    b_v: str|None = None,
    crf: int|None = None,
    q_v: int|None = None,
    maxrate: str|None = None,
    bufsize: str|None = None,
    framerate: int|None = None,
    fps: str|None = None,
    s: str|None = None,
    aspect: str|None = None,
    pix_fmt: str|None = None,
    vframes: int|None = None,
    keyint_min: int|None = None,
    g: int|None = None,
    bf: int|None = None,
    profile_v: str|None = None,
    level: str|None = None,
    tune: str|None = None,
    # Audio Output Options
    c_a: str|None = None,
    b_a: str|None = None,
    ar: str|None = None,
    ac: int|None = None,
    vol: str|None = None,
    aframes: int|None = None,
    profile_a: str|None = None,
    q_a: int|None = None,
    # Filters
    v_f: str|None = None,
    a_f: str|None = None,
    filter_complex: str|None = None,
    # Format & Container Options
    f: str|None = None,
    movflags: str|None = None,
    brand: str|None = None,
    # Hardware Acceleration (Output)
    hwaccel: str|None = None,
    hwaccel_output_format: str|None = None,
    vaapi_device: str|None = None,
    # Encoding Presets & Quality
    preset: str|None = None,
    x264_params: str|None = None,
    x265_params: str|None = None,
    # Two-pass encoding
    pass_: int|None = None,
    passlogfile: str|None = None,
    # Stream Control
    an: bool = False,
    vn: bool = False,
    sn: bool = False,
    dn: bool = False,
    # Metadata
    metadata: dict[str, str]|None = None,
    # Subtitles
    c_s: str|None = None,
    # Threading & Performance
    threads: int|None = None,
    # Generic extensibility
    other_args: list[tuple[str,str]]|None = None,
    other_flags: list[str]|None = None,
) -> FFOutput:
    """Create an FFOutput object with comprehensive FFmpeg output options.
    
    This function provides a convenient interface for creating FFOutput objects with all
    available FFmpeg output parameters. It wraps the FFOutputArgs dataclass and provides
    a cleaner API for specifying output file configurations and encoding settings.
    
    Args:
        path: Output file path.
        
        # File Handling
        y: Overwrite output file if it exists (maps to -y flag).
        
        # Stream Selection & Mapping
        maps: List of stream mapping specifications (e.g., ['0:v:0', '1:a:0']).
        map_metadata: Metadata mapping from input (e.g., '0', '-1').
        map_chapters: Chapter mapping from input (e.g., '0', '-1').
        
        # Timing & Seeking
        ss: Start time offset for output (e.g., '00:00:10', '10').
        t: Output duration (e.g., '00:01:30', '90').
        duration: Alternative duration specification.
        to: End time for output (e.g., '00:02:00', '120').
        
        # Video Output Options
        c_v: Video codec ('libx264', 'libx265', 'libvpx-vp9', 'copy').
        b_v: Video bitrate ('1000k', '2M', '500k').
        crf: Constant rate factor for quality-based encoding (0-51, lower = better).
        q_v: Video quality scale (lower = better, codec dependent).
        maxrate: Maximum bitrate for rate control ('2M', '1000k').
        bufsize: Buffer size for rate control ('2M', '1000k').
        framerate: Output frame rate (25, 30, 60).
        fps: Alternative frame rate specification.
        s: Output frame size as 'WxH' ('1920x1080', '1280x720').
        aspect: Output aspect ratio ('16:9', '4:3', '1.78').
        pix_fmt: Output pixel format ('yuv420p', 'yuv444p', 'rgb24').
        vframes: Number of video frames to output.
        keyint_min: Minimum GOP size (keyframe interval).
        g: GOP size (keyframe interval, e.g., 30, 60).
        bf: Number of B-frames (0-16).
        profile_v: Video profile ('baseline', 'main', 'high').
        level: Video level ('3.0', '4.0', '5.1').
        tune: Encoding tune ('film', 'animation', 'stillimage', 'fastdecode').
        
        # Audio Output Options
        c_a: Audio codec ('aac', 'libmp3lame', 'libopus', 'copy').
        b_a: Audio bitrate ('128k', '192k', '320k').
        ar: Audio sample rate in Hz ('48000', '44100').
        ac: Number of audio channels (1 for mono, 2 for stereo).
        vol: Audio volume adjustment ('0.5', '2.0').
        aframes: Number of audio frames to output.
        profile_a: Audio profile ('aac_low', 'aac_he').
        q_a: Audio quality scale (codec dependent).
        
        # Filters
        v_f: Video filter chain ('scale=1280:720', 'fps=30').
        a_f: Audio filter chain ('volume=0.5', 'highpass=f=200').
        filter_complex: Complex filter graph for multi-input operations.
        
        # Format & Container Options
        f: Output format ('mp4', 'avi', 'mkv', 'gif').
        movflags: MOV/MP4 specific flags ('faststart', '+faststart').
        brand: Brand for MP4 container ('mp42', 'isom').
        
        # Hardware Acceleration
        hwaccel: Hardware acceleration method ('cuda', 'vaapi', 'qsv').
        hwaccel_output_format: Hardware accelerated output format.
        vaapi_device: VAAPI device specification ('/dev/dri/renderD128').
        
        # Encoding Presets & Quality
        preset: Encoding preset ('ultrafast', 'fast', 'medium', 'slow', 'veryslow').
        x264_params: x264-specific parameters as string.
        x265_params: x265-specific parameters as string.
        
        # Stream Control
        an: Disable audio streams.
        vn: Disable video streams (audio-only output).
        sn: Disable subtitle streams.
        dn: Disable data streams.
        
        # Metadata
        metadata: Metadata key-value pairs ({'title': 'My Video', 'artist': 'Author'}).
        
        # Subtitles
        c_s: Subtitle codec ('srt', 'ass', 'copy').
        
        # Performance
        threads: Number of encoding threads (0 for auto, or specific number).
        
        # Extensibility
        other_args: Additional output arguments as (name, value) tuples.
        other_flags: Additional output flags as strings.
    
    Returns:
        FFOutput: Configured output specification for FFmpeg commands.
    
    Examples:
        Basic video compression:
            >>> out = ffoutput("compressed.mp4", c_v="libx264", crf=23, overwrite=True)
        
        High quality with specific bitrate:
            >>> out = ffoutput("output.mp4", c_v="libx264", b_v="5M", 
            ...                c_a="aac", b_a="128k", overwrite=True)
        
        Resize and convert to GIF:
            >>> out = ffoutput("animation.gif", v_f="scale=500:-1,fps=10", overwrite=True)
        
        Extract audio only:
            >>> out = ffoutput("audio.mp3", vn=True, c_a="libmp3lame", overwrite=True)
        
        Hardware accelerated encoding:
            >>> out = ffoutput("output.mp4", c_v="h264_nvenc", preset="fast", 
            ...                crf=20, overwrite=True)
        
        Custom metadata and fast start:
            >>> out = ffoutput("video.mp4", c_v="libx264", movflags="faststart",
            ...                metadata={"title": "My Video", "artist": "Author"}, 
            ...                overwrite=True)
        
        Thumbnail generation:
            >>> out = ffoutput("thumb.jpg", vframes=1, s="320x240", overwrite=True)
        
        Two-pass encoding:
            >>> out = ffoutput("output.mp4", c_v="libx264", b_v="1000k", 
            ...                preset="slow", overwrite=True)
    """
    return FFOutput(
        path=path if not isinstance(path, Path) else str(path),
        args=FFOutputArgs(
            y=y,
            maps=maps or [],
            map_metadata=map_metadata,
            map_chapters=map_chapters,
            ss=ss,
            t=t,
            duration=duration,
            to=to,
            c_v=c_v,
            b_v=b_v,
            crf=crf,
            q_v=q_v,
            maxrate=maxrate,
            bufsize=bufsize,
            framerate=framerate,
            fps=fps,
            s=s,
            aspect=aspect,
            pix_fmt=pix_fmt,
            vframes=vframes,
            keyint_min=keyint_min,
            g=g,
            bf=bf,
            profile_v=profile_v,
            level=level,
            tune=tune,
            c_a=c_a,
            b_a=b_a,
            ar=ar,
            ac=ac,
            vol=vol,
            aframes=aframes,
            profile_a=profile_a,
            q_a=q_a,
            v_f=v_f,
            a_f=a_f,
            filter_complex=filter_complex,
            f=f,
            movflags=movflags,
            brand=brand,
            hwaccel=hwaccel,
            hwaccel_output_format=hwaccel_output_format,
            vaapi_device=vaapi_device,
            preset=preset,
            x264_params=x264_params,
            x265_params=x265_params,
            pass_=pass_,
            passlogfile=passlogfile,
            an=an,
            vn=vn,
            sn=sn,
            dn=dn,
            metadata=metadata,
            c_s=c_s,
            threads=threads,
            other_args=other_args,
            other_flags=other_flags,
        )
    )





@dataclasses.dataclass(repr=False)
class FFMPEGResult:
    '''A class to represent the result of an FFMPEG command.
    Description: this is a container for both the subprocess.CompletedProcess and 
    the FFMPEG command that was run to generate it. You can access the command's
    output (stderrr), return code, etc. via this class.
    '''
    command: FFMPEG
    result: subprocess.CompletedProcess
    
    @property
    def output(self) -> str:
        '''Return progress and diagnostic output of the FFMPEG command (note: ffmpeg sends it to stdout).'''
        return self.result.stderr.strip()

    @property
    def stderr(self) -> str:
        '''Return progress and diagnostic output of the FFMPEG command (ffmpeg sends it to stdout).'''
        return self.result.stderr.strip()

    @property
    def stdout(self) -> str:
        '''Return stdout of the FFMPEG command. This is unliklely to be useful.'''
        return self.result.stdout.strip()

    @property
    def output_files(self) -> list[Path]:
        '''Return the output file paths of the FFMPEG command.'''
        return [Path(output.path) for output in self.command.outputs]
    
    @property
    def output_file(self) -> Path:
        '''Return the first output file path of the FFMPEG command (for backward compatibility).'''
        if self.command.outputs:
            return Path(self.command.outputs[0].path)
        raise ValueError("No output files specified in command.")

    @property
    def returncode(self) -> int:
        '''Return the return code of the FFMPEG command.'''
        return self.result.returncode
    
    def __repr__(self) -> str:
        '''Return a string representation of the FFMPEGResult.'''
        return f"{self.__class__.__name__}(command={self.command.get_command()}, returncode={self.returncode}, output_length={len(self.result.stderr)})"


def run_ffmpeg_subprocess(
    cmd: list[str], 
    timeout: float|None = None, 
    cwd: str|Path|None = None, 
    env: str|Path|None = None
) -> subprocess.CompletedProcess:
    '''Run a subprocess with the given command and parameters.'''
    from ....jobs.resources import (
        register_process,
        terminate_process,
        unregister_process,
    )

    process: subprocess.Popen[str] | None = None
    try:
        popen_kwargs: dict[str, typing.Any] = {}
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=env,
            **popen_kwargs,
        )
        register_process(process)
        stdout, stderr = process.communicate(timeout=timeout)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, cmd, stdout, stderr)
        return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
    except subprocess.CalledProcessError as e:
        error_msg = f"FFMPEG command failed: {' '.join(cmd)}"
        raise FFMPEGExecutionError.from_stdout_stderr(
            stdout=e.stdout,
            stderr=e.stderr,
            msg=f'{error_msg} - {e.stderr.strip() if e.stderr else "<no stderr output>"}'
        ) from e
        
    except subprocess.TimeoutExpired:
        if process is not None:
            terminate_process(process)
        raise FFMPEGCommandTimeoutError(f"FFMPEG command timed out after {timeout} seconds: {' '.join(cmd)}")
    except FileNotFoundError:
        raise FFMPEGNotFoundError("FFMPEG not found in PATH. Please ensure FFMPEG is installed and available.")
    except BaseException:
        if process is not None:
            terminate_process(process)
        raise
    finally:
        if process is not None:
            unregister_process(process)



class CmdArgs(list[str]):
    '''Class to build command line arguments for any terminal command.'''
    @classmethod
    def from_dict(cls, args: dict[str, str], flags: dict[str, bool]) -> typing.Self:
        '''Create CmdArgs from a dictionary of name-value pairs.'''
        cmd_args = cls()
        cmd_args.add_args(list(args.items()))
        cmd_args.add_flags([f for f,b in flags if b])
        return cmd_args

    def add_args(self, name_values: list[tuple[str, str|int|None]]):
        '''Add multiple arguments to the command.'''
        for name, value in name_values:
            if value is not None:
                self.extend([CmdArgs.add_dash(name), str(value)])

    def add_arg(self, name: str, value: str|int|None):
        '''Add an argument to the command.'''
        if value is not None:
            self.extend([CmdArgs.add_dash(name), str(value)])

    def add_flags(self, names: list[str]):
        '''Add multiple flags to the command.'''
        for name in names:
            self.append(CmdArgs.add_dash(name))

    def add_flag(self, name: str, enabled: bool = True):
        '''Add a flag to the command.'''
        if bool(enabled):
            self.append(CmdArgs.add_dash(name))

    @classmethod
    def add_dash(cls, name: str) -> str:
        '''Ensure the argument name starts with a dash.'''
        return name if name.startswith('-') else f'-{name}'

    @classmethod
    def from_annotated_types(cls, instance: typing.Type) -> typing.Self:
        '''Create CmdArgs from a dataclass with Annotated types.'''
        cmd_args = cls()
        for f in dataclasses.fields(instance):
            if typing.get_origin(f.type) is typing.Annotated:
                type_desc: str = typing.get_args(f.type)[1]
                value = getattr(instance, f.name)
                if value is not None:
                    if type_desc.startswith('arg='):
                        arg_name = type_desc.split('=',1)[1]
                        cmd_args.add_arg(arg_name, value)
                    elif type_desc.startswith('flag='):
                        flag_name = type_desc.split('=',1)[1]
                        cmd_args.add_flag(flag_name, value)
                    else:
                        raise NotImplementedError(f"Unsupported annotation type: {type_desc}. Check the class definition!")
        return cmd_args

    @classmethod
    def from_field_metadatas(cls, instance: typing.Type) -> typing.Self:
        '''Create CmdArgs from a dataclass with field metadata.'''
        cmd_args = cls()
        for f in dataclasses.fields(instance):
            if 'arg' in f.metadata and (value := getattr(instance, f.name)) is not None:
                cmd_args.add_arg(f.metadata['arg'], value)
            elif 'flag' in f.metadata and (value := getattr(instance, f.name)):
                cmd_args.add_flag(f.metadata['flag'], value)

        return cmd_args
