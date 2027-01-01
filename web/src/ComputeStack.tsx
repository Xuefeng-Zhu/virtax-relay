// Exploded view of a VM, a Point and the host. The top faces share an
// isometric projection so the mark, bevels and registration lines align.
const face = 'matrix(1 .53 -1 .53 0 0)'
const half = 'M-202 0 Q-202 4 -194 8 L-14 102 Q0 110 14 102 L194 8 Q202 4 202 0'
const lid = half + ' Q202 -4 194 -8 L14 -102 Q0 -110 -14 -102 L-194 -8 Q-202 -4 -202 0Z'
const side = (depth: number) =>
  half + 'v' + depth + ' q0 4 -8 8 l-180 94 q-14 8 -28 0 l-180 -94 q-8 -4 -8 -8Z'

function Enclosure({ light = false }: { light?: boolean }) {
  return (
    <>
      <path d={side(35)} fill={light ? 'url(#lpSilver)' : 'url(#lpInk)'} />
      <path d={half} transform="translate(0 33)" fill="none" stroke="#10131b" opacity=".25" />
      <path d={half} transform="translate(0 2)" fill="none" stroke="white" opacity=".35" />
      <g transform="matrix(1 -.523 0 1 26 96)">
        {Array.from({ length: 31 }, (_, i) => (
          <rect
            key={i}
            x={i * 4.8}
            y="7"
            width="2.6"
            height="17"
            rx="1.3"
            fill={light ? '#585b62' : '#0b0c0f'}
            stroke="#fff"
            strokeOpacity=".32"
            strokeWidth=".55"
          />
        ))}
      </g>
      <g transform="matrix(1 .523 0 1 -172 21)">
        <rect x="-2" y="8" width="37" height="9" rx="4" fill="#11141a" />
        {[0, 1, 2].map((i) => (
          <rect
            key={i}
            x={i * 10 + 2}
            y="10.5"
            width="5"
            height="4"
            rx="1.5"
            fill={i === 0 || !light ? '#ff6637' : '#66696c'}
          />
        ))}
        {!light &&
          [0, 1, 2].map((i) => (
            <g key={i} transform={`translate(${75 + i * 23} 3)`}>
              <rect width="18" height="16" rx="2" fill="#131519" stroke="#67696d" />
              <path d="M3 5h12v7H3z" fill="#030407" />
              <path d="M4 5h10" stroke="#968271" strokeDasharray="1 1" />
            </g>
          ))}
      </g>
      <path
        d={lid}
        fill={light ? 'url(#lpTop)' : 'url(#lpBoard)'}
        stroke={light ? '#c4c5c7' : '#55575d'}
        strokeWidth="1.3"
      />
    </>
  )
}

function Traces() {
  return (
    <g fill="none" strokeLinejoin="round">
      <g stroke="#c3c6ca" strokeWidth="1.1">
        <path d="M178 318 100 276H46L-30 236M162 336 67 286H5L-21 272M203 359 41 443H-4M213 375 73 449V510L-9 553M190 349 99 397H-8" />
        <path d="M481 338 639 255V215L711 177M494 350 590 300H705M481 374 628 451H714M456 380 571 441V478L707 550M461 386 554 435V491L641 537" />
        <path d="M143 171 80 138H32L-12 115M509 194 615 138V102L700 57M292 453 193 505V542L82 601M382 459 456 498V541L557 594" />
      </g>
      <g stroke="#ff6329" strokeWidth="1.6">
        <path
          id="lpCurrent"
          d="M-9 341H72L174 287M507 313 578 275V239L694 178M254 409 139 470V509L-6 586M433 410 517 454V511L624 568"
        />
        <use
          href="#lpCurrent"
          className="lpCurrent"
          stroke="#fff3c1"
          strokeWidth="2.4"
          strokeDasharray="19 295"
        />
      </g>
      {[
        [72, 341],
        [139, 509],
        [517, 454],
        [578, 239],
        [100, 276],
        [73, 449],
        [590, 300],
        [554, 491],
        [615, 138],
        [80, 138],
      ].map(([x, y], i) => (
        <g key={x} transform={`translate(${x} ${y})`} stroke={i < 4 ? '#fa5622' : '#999ea6'}>
          <circle r="5" fill="#fcfcfa" />
          <circle r="2" fill={i < 4 ? '#ff5623' : '#999ea6'} stroke="none" />
        </g>
      ))}
    </g>
  )
}

export function ComputeStack() {
  return (
    <svg className="lpStack" viewBox="0 0 680 580" aria-hidden="true">
      <defs>
        <linearGradient id="lpTop" x2=".85" y2=".9">
          <stop stopColor="#e0e1e4" />
          <stop offset=".44" stopColor="#fff" />
          <stop offset="1" stopColor="#eaebec" />
        </linearGradient>
        <linearGradient id="lpSilver">
          <stop stopColor="#c4c6ca" />
          <stop offset=".03" stopColor="#f7f8f9" />
          <stop offset=".47" stopColor="#dadbdd" />
          <stop offset=".50" stopColor="#caccd0" />
          <stop offset=".535" stopColor="#a5a9af" />
          <stop offset=".97" stopColor="#c3c7cb" />
          <stop offset="1" stopColor="#93979c" />
        </linearGradient>
        <linearGradient id="lpInk">
          <stop stopColor="#22252b" />
          <stop offset=".035" stopColor="#4a4c53" />
          <stop offset=".46" stopColor="#303237" />
          <stop offset=".495" stopColor="#292b2f" />
          <stop offset=".535" stopColor="#121418" />
          <stop offset=".98" stopColor="#26272c" />
          <stop offset="1" stopColor="#1b1d22" />
        </linearGradient>
        <linearGradient id="lpBoard" x2=".82" y2="1">
          <stop stopColor="#242329" />
          <stop offset=".61" stopColor="#51413e" />
          <stop offset="1" stopColor="#27282c" />
        </linearGradient>
        <linearGradient id="lpPoint" x2=".85" y2=".8">
          <stop stopColor="#ffd2ab" />
          <stop offset=".5" stopColor="#ff5b15" />
          <stop offset=".9" stopColor="#ff8842" />
          <stop offset="1" stopColor="#ffb47d" />
        </linearGradient>
        <linearGradient id="lpEdge">
          <stop stopColor="#ffa06b" />
          <stop offset=".05" stopColor="#ff561c" />
          <stop offset=".46" stopColor="#ff7732" />
          <stop offset=".5" stopColor="#ffae63" />
          <stop offset=".54" stopColor="#ff550b" />
          <stop offset=".95" stopColor="#eb3605" />
          <stop offset="1" stopColor="#ff8b49" />
        </linearGradient>
        <pattern id="lpMesh" width="11" height="11" patternUnits="userSpaceOnUse">
          <path d="M11 0H0V11" stroke="#fff" opacity=".48" fill="none" />
        </pattern>
        <pattern id="lpLattice" width="94" height="50" patternUnits="userSpaceOnUse">
          <path d="M0 0 94 50M0 50 94 0" stroke="#dfe0e1" strokeWidth=".85" />
        </pattern>
        <filter id="lpBlur" x="-.5" y="-.7" width="2" height="2.4">
          <feGaussianBlur stdDeviation="15" />
        </filter>
      </defs>
      <g className="lpField">
        <rect width="680" height="580" fill="url(#lpLattice)" />
        <Traces />
      </g>
      <g transform="translate(340 388)">
        <path
          d={lid}
          transform="translate(0 55) scale(1.04)"
          fill="#1e2430"
          opacity=".23"
          filter="url(#lpBlur)"
        />
        <path
          d={lid}
          transform="translate(0 50)"
          fill="#21222b"
          opacity=".22"
          filter="url(#lpBlur)"
        />
        <path d={side(12)} transform="translate(0 34) scale(.96)" fill="url(#lpInk)" />
        <Enclosure />
        <g transform={face} fill="none" stroke="#98918e" strokeWidth=".7">
          <rect x="-96" y="-96" width="192" height="192" rx="10" />
          <rect
            x="-80"
            y="-80"
            width="160"
            height="160"
            rx="4"
            strokeDasharray="1 4"
            strokeWidth="8"
          />
          <rect x="-65" y="-65" width="130" height="130" fill="#15171c" rx="6" />
        </g>
        <path
          d={lid}
          transform="translate(0 -16) scale(.94)"
          filter="url(#lpBlur)"
          fill="#ff4d00"
          opacity=".58"
        />
      </g>
      <path
        d="M146 152V393M534 152V393M340 238V495"
        fill="none"
        stroke="#92959a"
        strokeDasharray="4 5"
      />
      <g transform="translate(340 277)">
        <path
          d={lid}
          transform="translate(0 10)"
          filter="url(#lpBlur)"
          fill="#ff7e22"
          opacity=".54"
        />
        <path d={side(17)} fill="url(#lpEdge)" stroke="#ff571a" />
        <path d={half} transform="translate(0 13)" fill="none" stroke="#ffeeaf" strokeWidth="1.3" />
        <path d={lid} fill="url(#lpPoint)" stroke="#ff6616" strokeWidth="1.4" />
        <path d={lid} transform="scale(.98)" fill="none" stroke="#fff2c3" strokeWidth="1.7" />
        <g transform={face}>
          <rect
            x="-94"
            y="-94"
            width="188"
            height="188"
            rx="8"
            fill="url(#lpMesh)"
            stroke="#ffe4bd"
          />
          <rect x="-85" y="-85" width="170" height="170" rx="6" fill="#ff430c" opacity=".36" />
        </g>
        <path
          d={lid}
          transform="translate(0 -34) scale(.87)"
          filter="url(#lpBlur)"
          fill="#7d2000"
          opacity=".38"
        />
      </g>
      <g transform="translate(340 150)">
        <g className="lpFloating">
          <path d={side(12)} transform="translate(0 32) scale(.945)" fill="url(#lpInk)" />
          <Enclosure light />
          <path d={lid} transform="scale(.985)" fill="none" stroke="#fff" strokeWidth="2" />
          <g transform={face}>
            <rect x="-91" y="-91" width="182" height="182" rx="10" fill="none" stroke="#dadcdf" />
            {[-79, 79].flatMap((x) =>
              [-79, 79].map((y) => (
                <g key={x + ',' + y} transform={`translate(${x} ${y})`}>
                  <circle r="4" fill="#b3b6bc" stroke="#fff" />
                  <path d="M-2 0h4" stroke="#6c7079" strokeWidth="1.4" />
                </g>
              )),
            )}
            <g
              transform="rotate(-45) scale(4.45 5.8) translate(-18 -16.5)"
              fill="none"
              strokeLinejoin="round"
              strokeWidth="3.2"
              stroke="#c93e16"
            >
              <path id="lpMark" d="M6 19H16L23 11H29M6 25H17L24 17H30M6 13H13L18 8" />
              <use href="#lpMark" transform="translate(0 -.5)" stroke="#ff5729" />
            </g>
          </g>
        </g>
      </g>
    </svg>
  )
}
