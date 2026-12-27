use super::*;

#[test]
fn stalled_verification_fails_at_the_archive_deadline() {
	use std::task::{Context, Poll, Waker};

	network::runtime().unwrap().block_on(async {
		tokio::time::pause();
		let mut verification = std::pin::pin!(within_deadline(std::future::pending()));
		let cx = &mut Context::from_waker(Waker::noop());
		assert!(verification.as_mut().poll(cx).is_pending());
		// Poll either side of the deadline, allowing for Tokio's millisecond timer tick.
		let tick = Duration::from_millis(1);
		tokio::time::advance(DEADLINE - tick).await;
		assert!(verification.as_mut().poll(cx).is_pending());
		tokio::time::advance(2 * tick).await;
		let Poll::Ready(Err(error)) = verification.poll(cx) else {
			panic!("stalled verification did not fail at the deadline");
		};
		assert!(error.is::<tokio::time::error::Elapsed>(), "{error}");
	});
}

#[test]
fn an_empty_attestation_page_must_be_final() {
	let current = Cursor {
		url: "https://api.github.com/repos/a/b/attestations?per_page=1"
			.parse()
			.unwrap(),
		page: 1,
	};
	let link = r#"<https://api.github.com/repos/a/b/attestations?per_page=1&after=2>; rel="next""#;
	let next = next_page(Some(link), &current).unwrap().unwrap();
	let one = br#"{"attestations":[{"bundle_url":"https://example.com/b"}]}"#;
	assert!(read_page(&one[..], Some(&next)).unwrap().is_some());
	let empty = br#"{"attestations":[]}"#;
	assert!(read_page(&empty[..], None).unwrap().is_none());
	let error = read_page(&empty[..], Some(&next)).err().unwrap();
	assert_eq!(error.to_string(), "empty attestation page has a next page");
}
